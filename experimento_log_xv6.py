#!/usr/bin/env python3
"""Experimento: quitar una dependencia de persistencia del log de xv6 a la vez.

Uso:   python3 experimento_log_xv6.py RUTA_A_xv6-riscv [salida.json]
Antes: make kernel/kernel fs.img   (xv6-riscv sin modificar, QEMU >= 7.2)
No modifica su carpeta: trabaja con copias en un directorio temporal.

Supuesto: cada bloque de 1024 bytes llega entero al disco o no llega.
G1: bloques del log antes que la cabecera de commit
G2: cabecera de commit antes que las copias a destino
G3: copias a destino antes de borrar la cabecera
G4: cabecera borrada antes de reutilizar el log
"""
import sys, os, shutil, tempfile, time, select, subprocess, threading, random
import struct, hashlib, itertools, collections, json
from concurrent.futures import ThreadPoolExecutor

B = 1024
MAXK = 6                      # se omiten transacciones con mas bloques
SEMILLA = 2026                # semilla de las caidas reales
N_CAIDAS = 30
CLASES = ['NO_ARRANCA', 'CORRUPTO', 'MAL_SIN_SENALES', 'COMMIT_PERDIDO', 'CORRECTO']
CONDICIONES = ['control', 'G1', 'G2', 'G3', 'G4']

# Cargas: (preparacion sin medir, comandos medidos)
CARGAS = {
    'sobrescribir': (['echo antes > a'], ['echo despues > a', 'echo otra vez > a']),
    'directorios':  ([], ['mkdir x', 'mkdir x/y', 'rm x/y', 'rm x']),
    'enlaces':      (['echo uno > a', 'ln a b'], ['rm a', 'rm b']),
    'archivo_grande': ([], ['cat README README README README README README > g']),
}

XV6 = os.path.abspath(sys.argv[1])
SALIDA = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else 'resultados.json')
KERNEL = XV6 + '/kernel/kernel'

# ---------------------------------------------------------------- QEMU
def arrancar(img, cmds=(), log=None, timeout=20, matar_a_los=None):
    """Arranca xv6, ejecuta cmds y mata QEMU. Devuelve (termino_bien, consola)."""
    arg = ['qemu-system-riscv64', '-machine', 'virt', '-bios', 'none', '-kernel', KERNEL,
           '-m', '128M', '-smp', '1', '-nographic', '-global', 'virtio-mmio.force-legacy=false',
           '-device', 'virtio-blk-device,drive=x0,bus=virtio-mmio-bus.0']
    if log:   # blklogwrites: QEMU anota cada escritura, sin tocar xv6
        arg += ['-blockdev', f'driver=file,filename={img},node-name=f',
                '-blockdev', f'driver=file,filename={log},node-name=l',
                '-blockdev', 'driver=blklogwrites,file=f,log=l,node-name=x0']
    else:
        arg += ['-drive', f'file={img},if=none,format=raw,id=x0']
    p = subprocess.Popen(arg, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = bytearray()

    def esperar():
        ini, fin = len(out), time.time() + timeout
        while time.time() < fin:
            if select.select([p.stdout], [], [], 0.05)[0]:
                d = os.read(p.stdout.fileno(), 4096)
                if not d:
                    return False
                out.extend(d)
                if b'panic' in out:
                    t = time.time() + 1
                    while time.time() < t:
                        if select.select([p.stdout], [], [], 0.1)[0]:
                            out.extend(os.read(p.stdout.fileno(), 4096))
                    return False
                if len(out) > ini and out.endswith(b'$ '):
                    return True
        return False

    ok = esperar()
    reloj = None
    if matar_a_los is not None:            # caida real en un instante dado
        reloj = threading.Timer(matar_a_los, p.kill)
        reloj.start()
    for c in cmds:
        if not ok:
            break
        try:
            p.stdin.write(c.encode() + b'\n'); p.stdin.flush()
        except BrokenPipeError:
            ok = False
            break
        ok = esperar()
    if reloj:
        reloj.join()
    p.kill(); p.wait()
    return ok, out.decode(errors='replace')

# ---------------------------------------------------------------- traza
def leer_traza(ruta):
    """Formato dm-log-writes que genera blklogwrites. Devuelve [(bloque, datos)]."""
    t = open(ruta, 'rb').read()
    _, _, n, ss = struct.unpack_from('<QQQI', t, 0)
    off, w = ss, []
    for _ in range(n):
        sec, ns, flags, _ = struct.unpack_from('<QQQQ', t, off); off += ss
        datos = t[off:off + ns * ss]; off += ns * ss
        if ns == 0:                        # peticion de vaciado (flush)
            continue
        assert ns * ss == B and sec * ss % B == 0
        w.append((sec * ss // B, datos))
    return w

def aplicar(img, escrituras):
    for b, d in escrituras:
        img[b * B:b * B + B] = d

def transacciones(base, escrituras):
    T, L, cur, img = [], [], None, bytearray(base)
    for b, d in escrituras:
        if b == LOGSTART:
            if struct.unpack_from('<i', d)[0] > 0:
                cur, L = {'L': L, 'H': (b, d), 'D': []}, []
            elif cur:
                cur['C'] = (b, d); cur['S0'] = bytes(img)
                aplicar(img, cur['L'] + [cur['H']] + cur['D'] + [cur['C']])
                cur['S1'] = bytes(img); T.append(cur); cur = None
        elif LOGSTART < b < LOGSTART + NLOG:
            L.append((b, d))
        else:
            cur['D'].append((b, d))
    return T

# ---------------------------------------------------------------- verificador
def revisar(im):
    """Devuelve (propiedades violadas, arbol de archivos)."""
    err, usado, ino = [], {}, {}
    for i in range(1, NINODES):
        o = (ISTART + i // 16) * B + (i % 16) * 64
        tipo, _, _, nlink, tam = struct.unpack_from('<4hI', im, o)
        ad = struct.unpack_from('<13I', im, o + 12)
        if tipo == 0:
            continue
        if tipo not in (1, 2, 3):
            err.append('tipo')
        directos = [a for a in ad[:12] if a]
        indirectos = []
        if ad[12]:
            directos.append(ad[12])
            if NMETA <= ad[12] < SIZE:
                indirectos = [a for a in struct.unpack_from('<256I', im, ad[12] * B) if a]
        for a in directos + indirectos:
            if not NMETA <= a < SIZE:
                err.append('puntero_fuera'); continue
            if a in usado:
                err.append('bloque_doble')
            usado[a] = i
        datos = [a for a in ad[:12] if a] + indirectos
        crudo = b''.join(bytes(im[a * B:a * B + B]) for a in datos if NMETA <= a < SIZE)
        if tam > len(crudo):
            err.append('tamano_sin_bloques')
        ino[i] = (tipo, nlink, tam, crudo[:tam])
    for a in range(NMETA, SIZE):
        bit = (im[BMAP * B + a // 8] >> (a % 8)) & 1
        if bit and a not in usado:
            err.append('bloque_perdido')
        if not bit and a in usado:
            err.append('usado_marcado_libre')
    refs, subdirs, arbol, visto = collections.Counter(), collections.Counter(), {}, set()

    def recorrer(i, ruta, padre):
        visto.add(i)
        crudo = ino[i][3]
        nombres = {}
        for o in range(0, len(crudo) - 15, 16):
            n = struct.unpack_from('<H', crudo, o)[0]
            if n:
                nombres[crudo[o + 2:o + 16].split(b'\0')[0].decode('latin1')] = n
        if nombres.get('.') != i or nombres.get('..') != padre:
            err.append('punto_mal')
        for nombre, n in sorted(nombres.items()):
            if nombre in ('.', '..'):
                continue
            if n not in ino:
                err.append('entrada_a_inodo_libre'); continue
            refs[n] += 1
            tipo, nlink, _, cont = ino[n]
            r = ruta + '/' + nombre
            arbol[r] = (tipo, n, nlink, b'' if tipo == 1 else cont)
            if tipo == 1:
                subdirs[i] += 1
                if n not in visto:
                    recorrer(n, r, i)

    if 1 in ino:
        recorrer(1, '', 1)
    else:
        err.append('sin_raiz')
    for i, (tipo, nlink, _, _) in ino.items():
        if i != 1 and not refs[i]:
            err.append('inodo_huerfano'); continue
        if nlink != (1 + subdirs[i] if tipo == 1 else refs[i]):
            err.append('nlink')
    return sorted(set(err)), arbol

# ---------------------------------------------------------------- estados
def partes(ws, propias=False, no_vacias=False):
    k = len(ws)
    for r in range(1 if no_vacias else 0, k if propias else k + 1):
        yield from (list(c) for c in itertools.combinations(ws, r))

def estados(T, j):
    """(condicion, escrituras presentes, resultados aceptables, tamano de la desviacion, escrituras afectadas)"""
    x = T[j]
    L, H, D, C = x['L'], x['H'], x['D'], x['C']
    for s in partes(L):
        yield 'control', s, ('PRE',), 0, []
    for s in partes(D):
        yield 'control', L + [H] + s, ('POST',), 0, []
    yield 'control', L + [H] + D + [C], ('POST',), 0, []
    for s in partes(L, propias=True):
        faltan = [w for w in L if w not in s]
        yield 'G1', s + [H], ('PRE', 'POST'), len(faltan), faltan
    for s in partes(D, no_vacias=True):
        yield 'G2', L + s, ('PRE', 'POST'), len(s), s
    for s in partes(D, propias=True):
        faltan = [w for w in D if w not in s]
        yield 'G3', L + [H] + s + [C], ('POST',), len(faltan), faltan
    if j + 1 < len(T) and len(T[j + 1]['L']) <= MAXK:
        for s in partes(T[j + 1]['L'], no_vacias=True):
            yield 'G4', L + [H] + D + s, ('POST',), len(s), s

def recuperar(item):
    """Arranca xv6 sobre una imagen (ejecuta la recuperacion) y resume el resultado."""
    h, (S0, escrituras) = item
    img = bytearray(S0); aplicar(img, escrituras)
    ruta = f's_{h[:20]}.img'
    open(ruta, 'wb').write(img)
    ok, consola = arrancar(ruta)
    err, arbol, panico = [], None, None
    if ok:
        err, arbol = revisar(open(ruta, 'rb').read())
    else:
        panico = consola[consola.find('panic'):].split('\n')[0][:60] if 'panic' in consola else 'se cuelga'
    os.remove(ruta)
    return h, (ok, err, arbol, panico)

def clasificar(res, antes, despues, aceptables):
    ok, err, arbol, _ = res
    if not ok:
        return 'NO_ARRANCA', []
    if err:
        return 'CORRUPTO', err
    iguales = [n for n, a in (('PRE', antes), ('POST', despues)) if arbol == a]
    if any(n in aceptables for n in iguales):
        return 'CORRECTO', []
    return ('COMMIT_PERDIDO' if iguales else 'MAL_SIN_SENALES'), []

def zona(b):
    if b == LOGSTART:
        return 'cabecera del log'
    if LOGSTART < b < LOGSTART + NLOG:
        return f'log (posicion {b - LOGSTART - 1})'
    if ISTART <= b < BMAP:
        return 'bloque de inodos'
    if b == BMAP:
        return 'bitmap'
    return 'datos o directorio'

def preparar(prep, cmds, nombre):
    shutil.copy('inicial.img', 'base.img')
    if prep:
        assert arrancar('base.img', prep)[0], 'fallo la preparacion'
    base = open('base.img', 'rb').read()
    shutil.copy('base.img', 'work.img'); open('traza.log', 'wb').close()
    assert arrancar('work.img', cmds, log='traza.log')[0], 'fallo la carga ' + nombre
    w = leer_traza('traza.log')
    return base, w, transacciones(base, w)

# ---------------------------------------------------------------- principal
os.chdir(tempfile.mkdtemp())
print('trabajando en', os.getcwd(), flush=True)
shutil.copy(XV6 + '/fs.img', 'inicial.img')
assert arrancar('inicial.img')[0], 'xv6 no arranco'   # el 1er arranque crea /console
sb = open('inicial.img', 'rb').read()
_, SIZE, NBLOCKS, NINODES, NLOG, LOGSTART, ISTART, BMAP = struct.unpack_from('<8I', sb, B)
NMETA = SIZE - NBLOCKS
R = {'semilla': SEMILLA, 'cargas': {}, 'ejemplos': {}}

# 1) experimento principal
for nombre, (prep, cmds) in CARGAS.items():
    t0 = time.time()
    base, w, T = preparar(prep, cmds, nombre)
    trabajos, unicas, omitidas = [], {}, 0
    for j, x in enumerate(T):
        if len(x['L']) > MAXK:
            omitidas += 1; continue
        for cond, ws, ac, tam, afect in estados(T, j):
            img = bytearray(x['S0']); aplicar(img, ws)
            h = hashlib.sha256(img).hexdigest()
            unicas.setdefault(h, (x['S0'], ws))
            trabajos.append((j, cond, h, ac, tam, afect))
    with ThreadPoolExecutor(2) as ex:
        hechas = dict(ex.map(recuperar, unicas.items()))
    arboles = [(revisar(x['S0'])[1], revisar(x['S1'])[1]) for x in T]
    res = {c: collections.Counter() for c in CONDICIONES}
    inv = {c: collections.Counter() for c in CONDICIONES}
    uno = {c: [0, 0] for c in CONDICIONES[1:]}       # desviacion de 1 bloque: [fallan, total]
    minimo = {c: None for c in CONDICIONES[1:]}
    panicos = collections.Counter()
    for j, cond, h, ac, tam, afect in trabajos:
        cls, err = clasificar(hechas[h], *arboles[j], ac)
        res[cond][cls] += 1
        inv[cond].update(err)
        if cls == 'NO_ARRANCA':
            panicos[hechas[h][3]] += 1
        if cond == 'control':
            continue
        if tam == 1:
            uno[cond][1] += 1
            uno[cond][0] += cls != 'CORRECTO'
        if cls != 'CORRECTO':
            minimo[cond] = tam if minimo[cond] is None else min(minimo[cond], tam)
            if tam == 1:
                ej = {'carga': nombre, 'transaccion': j + 1, 'bloque': afect[0][0],
                      'zona': zona(afect[0][0]), 'clase': cls, 'violaciones': err}
                prev = R['ejemplos'].get(cond)
                if prev is None or CLASES.index(cls) < CLASES.index(prev['clase']):
                    R['ejemplos'][cond] = ej
    R['cargas'][nombre] = {
        'comandos': cmds, 'preparacion': prep, 'escrituras': len(w), 'transacciones': len(T),
        'omitidas': omitidas, 'bloques_por_tx': [len(x['L']) for x in T],
        'estados': len(trabajos), 'imagenes_distintas': len(unicas),
        'resultados': {c: dict(res[c]) for c in CONDICIONES},
        'invariantes': {c: dict(inv[c]) for c in CONDICIONES},
        'un_bloque': uno, 'desviacion_minima': minimo, 'panicos': dict(panicos)}
    print(nombre, 'tx', len(T), 'omitidas', omitidas, 'estados', len(trabajos), f'{time.time() - t0:.0f}s')
    for c in CONDICIONES:
        print('   ', c, dict(res[c]))
    json.dump(R, open(SALIDA, 'w'), indent=1)
    sys.stdout.flush()

# 2) validacion del verificador con danos puestos a mano
base, _, _ = preparar([], ['echo uno > a', 'echo dos > b', 'mkdir d'], 'validacion')
img = open('work.img', 'rb').read()
errores_limpios, arbol = revisar(img)
assert not errores_limpios
ino_a, ino_b, ino_d = arbol['/a'][1], arbol['/b'][1], arbol['/d'][1]

def pos(i):
    return (ISTART + i // 16) * B + (i % 16) * 64

def bloque0(im, i):
    return struct.unpack_from('<I', im, pos(i) + 12)[0]

def bit(im, a, v):
    k = BMAP * B + a // 8
    im[k] = im[k] | (1 << a % 8) if v else im[k] & ~(1 << a % 8)

def entrada(im, dir_ino, nombre):
    base_ = bloque0(im, dir_ino) * B
    for o in range(base_, base_ + B, 16):
        if im[o + 2:o + 16].split(b'\0')[0] == nombre and struct.unpack_from('<H', im, o)[0]:
            return o

DANOS = {
    'tipo': lambda m: struct.pack_into('<h', m, pos(ino_a), 7),
    'puntero_fuera': lambda m: struct.pack_into('<I', m, pos(ino_a) + 12, SIZE + 5),
    'bloque_doble': lambda m: struct.pack_into('<I', m, pos(ino_b) + 12, bloque0(m, ino_a)),
    'tamano_sin_bloques': lambda m: struct.pack_into('<I', m, pos(ino_a) + 8, 5000),
    'bloque_perdido': lambda m: bit(m, SIZE - 1, 1),
    'usado_marcado_libre': lambda m: bit(m, bloque0(m, ino_a), 0),
    'punto_mal': lambda m: struct.pack_into('<H', m, entrada(m, ino_d, b'..'), ino_a),
    'entrada_a_inodo_libre': lambda m: struct.pack_into('<h', m, pos(ino_a), 0),
    'inodo_huerfano': lambda m: struct.pack_into('<H', m, entrada(m, 1, b'a'), 0),
    'nlink': lambda m: struct.pack_into('<h', m, pos(ino_a) + 6, 3),
}
val = {}
for nombre, danar in DANOS.items():
    m = bytearray(img); danar(m)
    val[nombre] = nombre in revisar(m)[0]
m = bytearray(img); m[bloque0(m, ino_a) * B] ^= 1
e, a2 = revisar(m)
val['contenido_cambiado'] = (not e) and a2 != arbol
R['validacion'] = val
print('verificador: detecta', sum(val.values()), 'de', len(val), flush=True)
json.dump(R, open(SALIDA, 'w'), indent=1)

# 3) caidas reales: matar QEMU en un instante al azar
cmds = ['echo uno > a', 'mkdir d', 'echo dos > d/b', 'ln a c', 'rm a',
        'cat README README README > g', 'rm d/b', 'rm d']
base, _, T = preparar([], cmds, 'caidas')
validos = [revisar(T[0]['S0'])[1]] + [revisar(x['S1'])[1] for x in T]
shutil.copy('inicial.img', 'k.img')
t0 = time.time(); assert arrancar('k.img', cmds)[0]; dur = time.time() - t0
shutil.copy('inicial.img', 'k.img')
t0 = time.time(); arrancar('k.img'); arranque = time.time() - t0
trabajo = max(dur - arranque, 0.1)
rng = random.Random(SEMILLA)
caidas = []
for i in range(N_CAIDAS):
    shutil.copy('inicial.img', 'k.img')
    arrancar('k.img', cmds, matar_a_los=rng.uniform(0, trabajo))
    pendiente = struct.unpack_from('<i', open('k.img', 'rb').read(), LOGSTART * B)[0]
    ok, _ = arrancar('k.img')
    e, a = revisar(open('k.img', 'rb').read())
    caidas.append({'bloques_en_log': pendiente, 'arranca': ok, 'violaciones': e,
                   'estado_valido': a in validos,
                   'en_transaccion': validos.index(a) if a in validos else None})
R['caidas'] = {'comandos': cmds, 'transacciones': len(T), 'casos': caidas}
print('caidas reales:', len(caidas), '| correctas',
      sum(c['arranca'] and not c['violaciones'] and c['estado_valido'] for c in caidas),
      '| con log pendiente', sum(c['bloques_en_log'] > 0 for c in caidas),
      '| puntos distintos', len({c['en_transaccion'] for c in caidas}))
json.dump(R, open(SALIDA, 'w'), indent=1)
print('listo:', SALIDA)
