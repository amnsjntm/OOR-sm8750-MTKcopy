#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_kbuild_manager_list.py - add manager/manager_list.o to the KowSU Kbuild.
Runs after 10_enable's Kbuild edits; fail-fast + idempotent.
"""
import sys
from pathlib import Path

MARK = "fix_kbuild_manager_list"

def die(msg):
    print("FATAL[" + MARK + "]: " + msg)
    sys.exit(1)

def find_kbuild():
    cands = [
        Path("KernelSU/kernel/Kbuild"),
        Path("kernel_workspace/KernelSU/kernel/Kbuild"),
        Path("../KernelSU/kernel/Kbuild"),
        Path("common/drivers/kernelsu/Kbuild"),
        Path("../common/drivers/kernelsu/Kbuild"),
    ]
    for c in cands:
        if c.is_file():
            return c
    die("Kbuild not found in any known location")

p = find_kbuild()
t = p.read_text(encoding="utf-8")

LINE = "kernelsu-objs += manager/manager_list.o\n"
ANCHOR = "kernelsu-objs += manager/throne_tracker.o"

if LINE in t:
    print("[OK] Kbuild already has manager_list.o (idempotent skip)")
    sys.exit(0)

if t.count(ANCHOR) != 1:
    die("anchor (manager/throne_tracker.o) count=" + str(t.count(ANCHOR)))

t = t.replace(ANCHOR, ANCHOR + "\n" + LINE.rstrip("\n"))

if t.count(LINE.rstrip("\n")) != 1:
    die("post-verify: manager_list.o count")

p.write_text(t, encoding="utf-8")
print("[OK] Kbuild: +manager_list.o (" + str(p) + ")")
