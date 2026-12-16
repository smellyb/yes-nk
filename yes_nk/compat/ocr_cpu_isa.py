"""Keep the OCR's CPU kernels off Intel AMX.

OpenVINO runs the OCR in bfloat16 on any CPU that can, and on Intel Xeon
CPUs with AMX (Sapphire/Emerald/Granite Rapids) its oneDNN kernels then use
the AMX tile unit.  On some Windows machines with such a CPU that dies with
0xC000001D (illegal instruction) at the first OCR call, before any Python
error can be shown.

Gaming PCs (Intel Core, AMD Ryzen) have no AMX, so this cap changes nothing
for them; a Xeon with AMX keeps bfloat16 through AVX-512 instead.  A value
the user set themselves is kept.  oneDNN reads the cap once, at its first
CPU check, so this must run before any OCR model is built: yes_nk/__init__.py.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping

ISA_ENV = "ONEDNN_MAX_CPU_ISA"
NO_AMX_ISA = "AVX512_CORE_FP16"


def install_no_amx_cap(environ: MutableMapping[str, str] | None = None) -> bool:
    """Cap oneDNN below AMX unless a cap is already set.  True if set here."""

    environ = os.environ if environ is None else environ
    if environ.get(ISA_ENV, "").strip():
        return False
    environ[ISA_ENV] = NO_AMX_ISA
    return True
