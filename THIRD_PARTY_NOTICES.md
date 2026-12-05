# Third-party notices

`src/nanopynq/sensors/ov2640.py` is ported from [espressif/esp32-camera](https://github.com/espressif/esp32-camera)
(commit 281d951f75b6559adec3cdb8cf076366da103880):

- Register tables from `sensors/private_include/ov2640_settings.h`:
  Copyright 2015-2016 Espressif Systems (Shanghai) PTE LTD, Apache License 2.0 (`licenses/esp32-camera-LICENSE`).
- The window/zoom calculation from `sensors/ov2640.c` and the register names from
  `sensors/private_include/ov2640_regs.h`: part of the OpenMV project, Copyright (c) 2013/2014 Ibrahim Abdelkader,
  MIT license (`licenses/openmv-ov2640-LICENSE`).

`src/nanopynq/rtl/ddr3/` holds files of [e-karge/gowin-ddr3](https://github.com/e-karge/gowin-ddr3)
(commit 84a1a11681082fa599c61d3445ee173bc60ae659): `ddr3_cmd.sv`, `ddr3_init.sv`, `ddr3_calib.sv` unchanged,
and `ddr3_ctrl.sv`, `ddr3_phy_slow.sv` and `ddr3_phy_2to1.sv`. Eric Karge, Apache License 2.0 (`licenses/gowin-ddr3-LICENSE`). Its controller
core is derived from nand2mario's DDR3 controller for the Tang Primer 20K
([nand2mario/ddr3-tang-primer-20k](https://github.com/nand2mario/ddr3-tang-primer-20k), Apache License 2.0).
`ddr3_phy_slow.sv` is changed for nanopynq: the IDDR parameter reads DQ through IDDR in the IO blocks.
`ddr3_ctrl.sv` is changed for nanopynq: burst, din_burst and be_burst write all 8 words of a BL8 burst.
`ddr3_phy_2to1.sv` is changed for nanopynq: lock low also clears the write and read pipelines and turns DQ and DQS
back to their idle drive.

`tools/p0/gwjtag4k/bbasm_noboost_main.cc` is taken from a file of [YosysHQ/nextpnr](https://github.com/YosysHQ/nextpnr):
Copyright (C) 2018 Claire Xenia Wolf and Miodrag Milanovic, ISC license (the full notice is in the file).

## What a simulation built with `nanopynq build --sim` contains

nanopynq itself ships none of the code below. `nanopynq build --sim` links it into the `.wasm` it writes, from the
Verilator and Emscripten installed on the machine that builds. Whoever distributes such a `.wasm` distributes
this code in compiled form, under these terms (the versions are the ones CI builds with):

- The Verilator runtime (`verilated.cpp`, `verilated_threads.cpp` and their headers) of
  [Verilator](https://verilator.org) 5.055 (commit 0697660a6f7abfc084dd7f9b4505a95891a7a5a2): Copyright 2003-2026
  Wilson Snyder, licensed under LGPL-3.0-only or Artistic-2.0 at the recipient's choice. The simulations are built
  under the Artistic License 2.0 (`licenses/verilator-Artistic-2.0`): the runtime is unmodified and embedded,
  and the `.wasm` exports the functions of `docs/spec_sim_abi.md` and Emscripten's own start-up and stack helpers,
  no interface of Verilator's (section 8).
  The source is at https://github.com/verilator/verilator.
- The C and C++ runtime of [Emscripten](https://emscripten.org) 7.0.3
  (https://github.com/emscripten-core/emscripten):
  - Emscripten's own parts: Copyright (c) 2010-2014 Emscripten authors, MIT license or University of
    Illinois/NCSA Open Source License (`licenses/emscripten-LICENSE`).
  - musl (the C library): Copyright © 2005-2020 Rich Felker, et al., MIT license (`licenses/musl-COPYRIGHT`).
  - libc++, libc++abi and compiler-rt of the LLVM Project: Apache License 2.0 with LLVM Exceptions
    (`licenses/llvm-LICENSE`; libc++abi's and compiler-rt's own files differ from it in the library's name only).
  - dlmalloc: written by Doug Lea and released to the public domain (CC0 1.0).
- The harness (`src/nanopynq/data/sim/harness.cpp`) is part of nanopynq (MIT, `LICENSE`).
