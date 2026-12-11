# ¿Qué orden necesita el log de xv6?

Código y evidencia del artículo del curso IS-380 Sistemas Operativos (UNSCH).

**Autores:** Say Max Mendez Palomino y Hernán Renato Huicho Miguel
**Docente:** Dr. José Yauri

## Contenido

| Archivo | Descripción |
|---|---|
| `experimento_log_xv6.py` | Experimento principal: quita una dependencia de orden a la vez |
| `mutantes_log_xv6.py` | Experimento con kernels que alteran `commit()` |
| `salida.txt`, `resultados.json` | Resultados del experimento principal |
| `mutantes.txt`, `mutantes.json` | Resultados de los kernels alterados |

## Requisitos

Linux o WSL (no funciona con Python de Windows). En Debian:

```bash
sudo apt update
sudo apt install git make build-essential python3 qemu-system-misc gcc-riscv64-linux-gnu binutils-riscv64-linux-gnu
```

Los resultados incluidos se obtuvieron en Debian 13 sobre WSL, con QEMU 10.0.13.

## Cómo repetir los experimentos

Desde la carpeta de este repositorio:

```bash
git clone https://github.com/mit-pdos/xv6-riscv xv6-limpio
cd xv6-limpio && git checkout fa2ddcb && make kernel/kernel fs.img && cd ..
python3 -u experimento_log_xv6.py xv6-limpio | tee salida.txt
python3 -u mutantes_log_xv6.py xv6-limpio | tee mutantes.txt
```

Estos comandos reemplazan `salida.txt`, `mutantes.txt` y los archivos `.json` por los de la nueva ejecución.
El experimento principal tarda unos 10 minutos en el equipo usado; en otro puede variar.
La copia `xv6-limpio` no se modifica: los kernels alterados se compilan en carpetas temporales.
