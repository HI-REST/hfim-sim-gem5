# T-Head XTheadMemIdx / XTheadMemPair checks

Checks for the decoder in `gem5/src/arch/riscv/isa/formats/thead.isa`. Each
program is a static Linux ELF run on gem5 SE and on QEMU Xuantie user mode
(`qemu-riscv64 -cpu c906fdv`); the outputs must be identical.

- `gen.py` writes `thead_memtest.c`: all 49 instructions of both extensions
  over a grid of imm5, imm2, indices and offsets (1,208 cases), each also
  checked against a C model of the spec's Sail (`MODEL_MISMATCH` lines).
- `minor_same.c`: an increment store whose data register is its base,
  right after a `mv` of that register (the MinorCPU WAR case).
- `res_*.c`: reserved encodings; both simulators must raise an illegal
  instruction.
- `cna_funcs_test.c`: runs the machine code of `chk_memcmp` and
  `vot_memcpy` copied from a CNA image (`.incbin` of
  `hlh_chk_memcmp.bin` / `hlh_vot_memcpy.bin`, cut from the image's
  `.text` with objcopy and nm) over sizes 0..96 and larger, every
  alignment.

Build with the Xuantie toolchain:
`riscv64-unknown-linux-gnu-gcc -O1 -static -march=rv64imafdc_xtheadmemidx_xtheadmempair -mabi=lp64d`.
Run gem5 with `configs/deprecated/example/se.py --cpu-type=<CPU> --caches -c <elf>`
for AtomicSimpleCPU, TimingSimpleCPU, MinorCPU and DerivO3CPU.
