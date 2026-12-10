#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_selinux_hide_symbols.py - resolve non-exported selinux symbols via kallsyms.
Ported from KOWX712/KernelSU 5984b158. Fail-fast + idempotent.

Implementation note: anchors are located by searching for unique single-line
markers and inserting relative to them, never by matching large multi-line
blocks (those break on whitespace/line-ending differences).
"""
import sys
from pathlib import Path

MARK = "fix_selinux_hide_symbols"

def die(msg):
    print("FATAL[" + MARK + "]: " + msg)
    sys.exit(1)

def find_file():
    for c in [
        Path("KernelSU/kernel/feature/selinux_hide.c"),
        Path("kernel_workspace/KernelSU/kernel/feature/selinux_hide.c"),
        Path("../KernelSU/kernel/feature/selinux_hide.c"),
        Path("common/drivers/kernelsu/feature/selinux_hide.c"),
        Path("../common/drivers/kernelsu/feature/selinux_hide.c"),
    ]:
        if c.is_file():
            return c
    die("selinux_hide.c not found")

p = find_file()
raw = p.read_bytes()
t = raw.decode("utf-8")
if "cap_capable_fn" in t:
    print("[OK] already patched (idempotent skip)")
    sys.exit(0)

NL = "\r\n" if "\r\n" in t else "\n"
lines = t.split(NL)

def find_line(sub, expect=1):
    hits = [i for i, l in enumerate(lines) if sub in l]
    if len(hits) != expect:
        die("line marker %r -> %d hits (want %d)" % (sub, len(hits), expect))
    return hits[0]

# 1) function-pointer declarations, right after context_struct_compute_av_fn block
i = find_line("static void (*context_struct_compute_av_fn)")
# block ends on the line containing "= NULL;"
while i < len(lines) and "= NULL;" not in lines[i]:
    i += 1
if i >= len(lines):
    die("context_struct_compute_av_fn block end not found")
decl = [
    "",
    "static int (*cap_capable_fn)(const struct cred *cred, struct user_namespace *targ_ns, int cap,",
    "                             unsigned int opts) = NULL;",
    "static void (*audit_log_n_untrustedstring_fn)(struct audit_buffer *ab, const char *string, size_t len) = NULL;",
    "#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 6, 0)",
    "static int (*security_validate_transition_fn)(u32 oldsid, u32 newsid, u32 tasksid, u16 tclass) = NULL;",
    "#else",
    "static int (*security_validate_transition_fn)(struct selinux_state *state, u32 oldsid, u32 newsid, u32 tasksid,",
    "                                              u16 tclass) = NULL;",
    "#endif",
]
lines[i + 1:i + 1] = decl

# 2) compat macro -> pointer (two variants: >=6.6 and older, each once)
hits = [i for i, l in enumerate(lines) if "#define ksu_security_validate_transition_compat" in l]
if len(hits) != 2:
    die("compat macro lines -> %d (want 2)" % len(hits))
for i in hits:
    lines[i] = lines[i].replace("security_validate_transition(", "security_validate_transition_fn(", 1)

# 3) call sites
i = find_line("if (!cap_capable(current_cred(), &init_user_ns, CAP_MAC_ADMIN, CAP_OPT_NOAUDIT))")
lines[i] = lines[i].replace("if (!cap_capable(", "if (!cap_capable_fn || !cap_capable_fn(", 1)

i = find_line("audit_log_n_untrustedstring(ab, value, audit_size);")
lines[i] = lines[i].replace("audit_log_n_untrustedstring(", "audit_log_n_untrustedstring_fn(", 1)

i = find_line("rc = ksu_security_validate_transition_compat(isec->sid, newsid, sid, isec->sclass);")
indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
lines[i:i] = [indent + "if (!security_validate_transition_fn)", indent + "    goto call_orig;"]

# 4) resolve at init, right after the context_struct_compute_av_fn lookup
i = find_line('context_struct_compute_av_fn = find_kernel_symbol_exact("context_struct_compute_av");')
while i < len(lines) and lines[i].strip() != "}":
    i += 1
if i >= len(lines):
    die("resolve block end not found")
resolve = [
    "",
    '    cap_capable_fn = find_kernel_symbol_exact("cap_capable");',
    "    if (!cap_capable_fn)",
    '        pr_warn("cap_capable not found, setxattr force path disabled");',
    "",
    '    audit_log_n_untrustedstring_fn = find_kernel_symbol_exact("audit_log_n_untrustedstring");',
    "    if (!audit_log_n_untrustedstring_fn)",
    '        pr_warn("audit_log_n_untrustedstring not found, audit path disabled");',
    "",
    '    security_validate_transition_fn = find_kernel_symbol_exact("security_validate_transition");',
    "    if (!security_validate_transition_fn)",
    '        pr_warn("security_validate_transition not found, transition check disabled");',
]
lines[i + 1:i + 1] = resolve

out = NL.join(lines)
for needle in ("cap_capable_fn", "audit_log_n_untrustedstring_fn", "security_validate_transition_fn"):
    if out.count(needle) < 2:
        die("post-verify " + needle + " count=" + str(out.count(needle)))
if "security_validate_transition(__VA_ARGS__)" in out:
    die("direct call still present")
p.write_bytes(out.encode("utf-8"))
print("[OK] selinux_hide.c patched: 3 symbols via kallsyms (" + str(p) + ")")
