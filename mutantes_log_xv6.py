#!/usr/bin/env python3
"""Segundo experimento: kernels de xv6 con commit() alterado y corte tras cada escritura.

Uso:   python3 mutantes_log_xv6.py RUTA_A_xv6-riscv [salida.json]
Debe estar en la misma carpeta que experimento_log_xv6.py. No modifica la carpeta de xv6.
"""
import os, sys
AQUI = os.path.dirname(os.path.abspath(__file__))
if len(sys.argv) < 2:
    sys.exit(__doc__)
if len(sys.argv) < 3:
    sys.argv.append('mutantes.json')
exec(open(AQUI + '/experimento_log_xv6.py').read().split('# ---------------------------------------------------------------- principal')[0])

ORIGINAL = '''    write_log();      // Write modified blocks from cache to log
    write_head();     // Write header to disk -- the real commit
    install_trans(0); // Now install writes to home locations
    log.lh.n = 0;
    write_head(); // Erase the transaction from the log
'''
MUTANTES = {
    'original': ORIGINAL,
    'M1': 'write_head(); write_log(); install_trans(0); log.lh.n = 0; write_head();\n',
    'M2': 'write_log(); install_trans(0); write_head(); log.lh.n = 0; write_head();\n',
    'M3': ('write_log(); write_head();\n'
           'int n = log.lh.n; log.lh.n = 0; write_head(); log.lh.n = n;\n'
           'install_trans(0); log.lh.n = 0;\n'),
    'M4': 'write_log(); write_head(); install_trans(0); log.lh.n = 0;\n',
}

def compilar(nombre, cuerpo):
    destino = os.path.abspath('k_' + nombre)
    shutil.copytree(XV6, destino, ignore=shutil.ignore_patterns('.git'))
    ruta = destino + '/kernel/log.c'
    fuente = open(ruta).read()
    assert ORIGINAL in fuente, 'log.c no es el de la revision fa2ddcb'
    open(ruta, 'w').write(fuente.replace(ORIGINAL, cuerpo))
    subprocess.run(['make', '-C', destino, 'kernel/kernel'], check=True, capture_output=True)
    return destino + '/kernel/kernel'

os.chdir(tempfile.mkdtemp())
print('trabajando en', os.getcwd(), flush=True)
KERNELS = {m: compilar(m, c) for m, c in MUTANTES.items()}
KBUENO = KERNELS['original']
KERNEL = KBUENO
shutil.copy(XV6 + '/fs.img', 'inicial.img')
assert arrancar('inicial.img')[0]
sb = open('inicial.img', 'rb').read()
_, SIZE, NBLOCKS, NINODES, NLOG, LOGSTART, ISTART, BMAP = struct.unpack_from('<8I', sb, B)
NMETA = SIZE - NBLOCKS

def huella(img):
    return hashlib.sha256(img).hexdigest()

def es_cabecera_vacia(w):
    return w[0] == LOGSTART and struct.unpack_from('<i', w[1])[0] == 0

R = {m: {'puntos': 0, 'resultados': collections.Counter(), 'por_carga': {},
         'en_control': 0, 'en_su_condicion': 0, 'en_ninguna': 0} for m in MUTANTES}

for nombre, (prep, cmds) in CARGAS.items():
    KERNEL = KBUENO
    base, _, T = preparar(prep, cmds, nombre)
    arboles = [(revisar(x['S0'])[1], revisar(x['S1'])[1]) for x in T]
    sinteticos = collections.defaultdict(set)
    for j in range(len(T)):
        for cond, ws, *_ in estados(T, j):
            img = bytearray(T[j]['S0']); aplicar(img, ws)
            sinteticos[cond].add(huella(img))
    for m in MUTANTES:
        KERNEL = KERNELS[m]
        shutil.copy('base.img', 'work.img'); open('traza.log', 'wb').close()
        assert arrancar('work.img', cmds, log='traza.log')[0], f'{m} no completo {nombre}'
        w = leer_traza('traza.log')
        i = 0
        while es_cabecera_vacia(w[i]):     # escritura de la recuperacion al arrancar
            i += 1
        img = bytearray(base); aplicar(img, w[:i])
        puntos, unicas = [], {}
        for j, x in enumerate(T):
            n = len(x['L'])
            largo = 2 * n + (1 if m == 'M4' else 2)
            seg = w[i:i + largo]; i += largo
            log = [k for k, (b, d) in enumerate(seg) if LOGSTART < b < LOGSTART + NLOG]
            cab = [k for k, (b, d) in enumerate(seg) if b == LOGSTART and not es_cabecera_vacia((b, d))]
            assert len(seg) == largo and len(log) == n and len(cab) == 1, f'traza inesperada {m} {nombre}'
            confirmada = max(log + cab) + 1       # cabecera y todo el log en disco
            for k in range(1, largo + 1):
                aplicar(img, [seg[k - 1]])
                h = huella(img)
                unicas.setdefault(h, (bytes(img), []))
                puntos.append((j, h, ('POST',) if k >= confirmada else ('PRE', 'POST')))
        assert all(es_cabecera_vacia(x) for x in w[i:]), 'sobran escrituras'
        KERNEL = KBUENO                     # la recuperacion es la de xv6 sin cambios
        with ThreadPoolExecutor(2) as ex:
            hechas = dict(ex.map(recuperar, unicas.items()))
        c = collections.Counter()
        cond = 'G' + m[1] if m != 'original' else None
        for j, h, ac in puntos:
            c[clasificar(hechas[h], *arboles[j], ac)[0]] += 1
            if h in sinteticos['control']:
                R[m]['en_control'] += 1
            elif cond and h in sinteticos[cond]:
                R[m]['en_su_condicion'] += 1
            else:
                R[m]['en_ninguna'] += 1
        R[m]['puntos'] += len(puntos)
        R[m]['resultados'].update(c)
        R[m]['por_carga'][nombre] = dict(c)
        print(f'{nombre:15} {m:8} puntos {len(puntos):4} {dict(c)}', flush=True)
        json.dump(R, open(SALIDA, 'w'), indent=1)

print('\nTOTAL')
for m, r in R.items():
    print(f"{m:8} puntos {r['puntos']} {dict(r['resultados'])}  imagenes: control {r['en_control']}, "
          f"condicion {r['en_su_condicion']}, ninguna {r['en_ninguna']}")
print('listo:', SALIDA)
