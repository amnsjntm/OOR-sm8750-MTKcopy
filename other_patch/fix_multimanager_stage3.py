#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_multimanager_stage3.py - add BakaSU-compatible multi-manager ioctls to
KowSU: uapi structs/consts (103/105) + dispatch handlers + command table entries.
Runs after 10_enable + v6 fixer + hook-type fixer; fail-fast + idempotent.
"""
import sys
from pathlib import Path

MARK = "fix_multimanager_stage3"

def die(msg):
    print("FATAL[" + MARK + "]: " + msg)
    sys.exit(1)

UAPI_BLOCK = r'''
/* stage3: multi-manager coexistence (BakaSU private ioctl range 100+) */
struct ksu_manager_entry {
    __u32 uid;
    __u8 signature_index;
} __attribute__((packed));

static const __u8 DYNAMIC_MANAGER_OP_SET = 0;
static const __u8 DYNAMIC_MANAGER_OP_GET = 1;
static const __u8 DYNAMIC_MANAGER_OP_WIPE = 2;
static const __u8 DYNAMIC_MANAGER_OP_SET_SYNCHRONOUS = 3;

struct ksu_dynamic_manager_cmd {
    __u8 operation;
    unsigned int size;
    __u8 hash[64];
};

struct ksu_get_managers_cmd {
    __u16 count;
    __u16 total_count;
    struct ksu_manager_entry managers[];
} __attribute__((packed));

static const __u32 KSU_IOCTL_DYNAMIC_MANAGER = _IOC(_IOC_READ | _IOC_WRITE, 'K', 103, 0);
static const __u32 KSU_IOCTL_GET_MANAGERS = _IOC(_IOC_READ | _IOC_WRITE, 'K', 105, 0);
'''

HANDLERS_BLOCK = r'''
/* stage3: multi-manager coexistence handlers (BakaSU private ioctls 103/105) */
#ifndef CONFIG_KSU_DISABLE_MANAGER
extern int ksu_handle_dynamic_manager(struct ksu_dynamic_manager_cmd *cmd);
extern int ksu_handle_get_managers_cmd(struct ksu_get_managers_cmd __user *arg,
                                       struct ksu_get_managers_cmd *cmd);
#endif

static int do_dynamic_manager(void __user *arg)
{
    struct ksu_dynamic_manager_cmd cmd;
    int ret;

    if (copy_from_user(&cmd, arg, sizeof(cmd))) {
        pr_err("dynamic_manager: copy_from_user failed\n");
        return -EFAULT;
    }

    ret = ksu_handle_dynamic_manager(&cmd);
    if (ret)
        return ret;

    if (cmd.operation == DYNAMIC_MANAGER_OP_GET && copy_to_user(arg, &cmd, sizeof(cmd))) {
        pr_err("dynamic_manager: copy_to_user failed\n");
        return -EFAULT;
    }

    return 0;
}

static int do_get_managers(void __user *arg)
{
    struct ksu_get_managers_cmd cmd;
    int ret;

    if (copy_from_user(&cmd, arg, sizeof(cmd)))
        return -EFAULT;

    ret = ksu_handle_get_managers_cmd(arg, &cmd);
    if (ret)
        return ret;

    if (copy_to_user(arg, &cmd, sizeof(cmd)))
        return -EFAULT;

    return 0;
}
'''

ENTRIES_BLOCK = '''    {
        .cmd = KSU_IOCTL_DYNAMIC_MANAGER,
        .name = "DYNAMIC_MANAGER",
        .handler = do_dynamic_manager,
        .perm_check = manager_or_root
    },
    {
        .cmd = KSU_IOCTL_GET_MANAGERS,
        .name = "GET_MANAGERS",
        .handler = do_get_managers,
        .perm_check = manager_or_root
    },
'''

def find(rel, cands):
    for c in cands:
        if (Path(c) / rel).is_file():
            return Path(c) / rel
    die(rel + " not found in any known location")

uapi = find("uapi/supercall.h", [
    "KernelSU", "kernel_workspace/KernelSU", "../KernelSU",
])
t = uapi.read_text(encoding="utf-8")

if "KSU_IOCTL_DYNAMIC_MANAGER" in t:
    print("[OK] uapi already patched (idempotent skip)")
else:
    hook_anchor = "static const __u32 KSU_IOCTL_HOOK_TYPE = _IOC(_IOC_READ, 'K', 101, 0);"
    fallback = "static const __u32 KSU_IOCTL_LOOKUP_SYMBOLS = _IOW('K', 22, struct ksu_lookup_symbols_cmd);"
    if t.count(hook_anchor) == 1:
        t = t.replace(hook_anchor, hook_anchor + "\n" + UAPI_BLOCK)
    elif t.count(fallback) == 1:
        t = t.replace(fallback, fallback + "\n" + UAPI_BLOCK)
    else:
        die("uapi anchor count: hook=" + str(t.count(hook_anchor)) + " fallback=" + str(t.count(fallback)))
    for needle in ("KSU_IOCTL_DYNAMIC_MANAGER", "KSU_IOCTL_GET_MANAGERS",
                   "struct ksu_dynamic_manager_cmd", "struct ksu_get_managers_cmd",
                   "struct ksu_manager_entry"):
        if needle not in t:
            die("uapi post-verify missing: " + needle)
    uapi.write_text(t, encoding="utf-8")
    print("[OK] uapi: structs + 103/105 added (" + str(uapi) + ")")

disp = find("kernel/supercall/dispatch.c", [
    "KernelSU", "kernel_workspace/KernelSU", "../KernelSU",
    "common/drivers/kernelsu", "../common/drivers/kernelsu",
])
d = disp.read_text(encoding="utf-8")

if "do_dynamic_manager" in d:
    print("[OK] dispatch already patched (idempotent skip)")
else:
    anchor = "static int do_report_event(void __user *arg)"
    if d.count(anchor) != 1:
        die("dispatch handler anchor count=" + str(d.count(anchor)))
    d = d.replace(anchor, HANDLERS_BLOCK + "\n" + anchor)

    sentinel = "    {\n        .cmd = 0,\n        .name = NULL,\n        .handler = NULL,\n        .perm_check = NULL\n    } // Sentinel"
    if d.count(sentinel) != 1:
        die("dispatch sentinel count=" + str(d.count(sentinel)))
    d = d.replace(sentinel, ENTRIES_BLOCK + sentinel)

    for needle in ('static int do_dynamic_manager',
                   'static int do_get_managers',
                   '.name = "DYNAMIC_MANAGER"',
                   '.name = "GET_MANAGERS"'):
        if needle not in d:
            die("dispatch post-verify missing: " + needle)
    if d.count("// Sentinel") != 1:
        die("dispatch sentinel damaged")
    if d.count('"DYNAMIC_MANAGER"') != 1 or d.count('"GET_MANAGERS"') != 1:
        die("dispatch entry count wrong")

    disp.write_text(d, encoding="utf-8")
    print("[OK] dispatch: handlers + table entries (" + str(disp) + ")")
