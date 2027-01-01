#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LZ4KDS 驱动 KO 的 ELF 门禁（一加13T / PKX110，6.6.118-android15-8）。

check_abi.py 只比对「我们内核导出的符号」；本脚本校验「编出来的 .ko 本身」：
vermagic、depends、导出符号及 CRC、导入符号 CRC、LZ4KDS 功能面。任一项不过即退出 1。

用法：
    python3 verify_ko.py <ko> [--exports E.tsv] [--reference R.tsv]
                          [--zsmalloc-symvers S.symvers] [--build-symvers vmlinux.symvers] [--json]

退出码：0 全过；1 任一门禁 FAIL；2 输入缺失或 ELF 解析失败。
"""
import argparse
import json
import struct
import sys
from pathlib import Path

# ---- 一加13T 的硬性事实（来源：other_patch/lz4kds/abi/ 与真机 OEM KO 实测）----
VERMAGIC_PREFIX = '6.6.118-android15-8-'
# Linux 6.6 same_magic()：MODVERSIONS 下跳过第一个空格前的版本段，只比后面的标志串。
VERMAGIC_FLAGS = 'SMP preempt mod_unload modversions aarch64'
MUST_DEPENDS = 'oplus_bsp_zsmalloc'
# 5 个必需导出：原厂驱动全部以 EXPORT_SYMBOL_GPL 导出，下游厂商模块按此链接。
REQUIRED_EXPORTS_GPL = (
    'free_zram_is_ok',
    'get_mem_cgroup_app_name',
    'get_mem_cgroup_app_uid',
    'get_next_memcg',
    'get_next_memcg_break',
)
REQUIRED_LZ4KDS_SYMS = (
    'crystal_sddc_create',
    'crystal_sddc_read_page',
    'crystal_lz4kd_encode',
    'crystal_lz4kd_decode',
    'crystal_lz4kd_encode_delta',
    'crystal_lz4kd_decode_delta',
)
REQUIRED_PARAMS = (
    'zram_algo', 'zram_size_mb', 'lz4kds_nodegrade',
    'selftest_codec', 'selftest_io',
)

EM_AARCH64 = 183
ET_REL = 1
SHT_SYMTAB = 2
SHT_RELA = 4
SHN_UNDEF = 0
SHN_ABS = 0xfff1

NT_GNU_PROPERTY_TYPE_0 = 5
GNU_PROPERTY_AARCH64_FEATURE_1_AND = 0xc0000000
GNU_PROPERTY_AARCH64_FEATURE_1_PAC = 1 << 1


class ParseError(Exception):
    pass


class Ko:
    """最小 ELF64 解析器：只取门禁需要的节。"""

    def __init__(self, path):
        self.path = Path(path)
        self.data = self.path.read_bytes()
        d = self.data
        if len(d) < 64 or d[:4] != b'\x7fELF':
            raise ParseError(f'{path}: 不是 ELF 文件')
        if d[4] != 2 or d[5] != 1:
            raise ParseError(f'{path}: 不是 ELF64 little-endian (class={d[4]}, data={d[5]})')
        self.e_machine, = struct.unpack_from('<H', d, 18)
        self.e_type, = struct.unpack_from('<H', d, 16)
        e_shoff, = struct.unpack_from('<Q', d, 40)
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from('<HHH', d, 58)
        if e_shoff == 0 or e_shnum == 0:
            raise ParseError(f'{path}: 无节头表')
        shstr_off, shstr_sz = struct.unpack_from('<QQ', d, e_shoff + e_shstrndx * e_shentsize + 24)
        shstr = d[shstr_off:shstr_off + shstr_sz]
        self.sections = {}
        self._raw = []
        for i in range(e_shnum):
            p = e_shoff + i * e_shentsize
            (name, stype, flags, addr, off, size, link, info, align, entsize) = struct.unpack_from('<IIQQQQIIQQ', d, p)
            end = shstr.find(b'\0', name)
            sname = shstr[name:end].decode('ascii', 'replace')
            self.sections[sname] = dict(type=stype, off=off, size=size, link=link, info=info, entsize=entsize, idx=i)
            self._raw.append((sname, stype, off, size, link, entsize))
        self._order = [r[0] for r in self._raw]

    def sec(self, name):
        return self.sections.get(name)

    def cstr(self, pos, limit=None):
        limit = len(self.data) if limit is None else limit
        if pos >= limit:
            raise ParseError(f'{self.path}: 字符串起点 0x{pos:x} 超出范围 0x{limit:x}')
        end = self.data.find(b'\0', pos, limit)
        if end < 0:
            raise ParseError(f'{self.path}: 字符串在 0x{pos:x} 处（限 0x{limit:x}）无终止符')
        return self.data[pos:end].decode('utf-8', 'replace')

    def modinfo(self):
        s = self.sec('.modinfo')
        if not s:
            raise ParseError(f'{self.path}: 缺 .modinfo 节')
        blob = self.data[s['off']:s['off'] + s['size']]
        out = {}
        for item in blob.split(b'\0'):
            if b'=' in item:
                k, v = item.split(b'=', 1)
                out.setdefault(k.decode(), []).append(v.decode('utf-8', 'replace'))
        return out

    def symbols(self):
        s = self.sec('.symtab')
        if not s:
            raise ParseError(f'{self.path}: 缺 .symtab 节')
        strtab = self._raw[s['link']] if s['link'] < len(self._raw) else None
        if not strtab:
            raise ParseError(f'{self.path}: .symtab 的 sh_link={s["link"]} 指向无效节')
        _, _, stro, strsz, _, _ = strtab
        entsize = s['entsize'] or 24
        n = s['size'] // entsize
        defined, undef = {}, {}
        for i in range(n):
            p = s['off'] + i * entsize
            nameoff, info, other, shndx, value, size = struct.unpack_from('<IBBHQQ', self.data, p)
            name = self.cstr(stro + nameoff, stro + strsz)
            if not name:
                continue
            if shndx == SHN_UNDEF:
                undef[name] = dict(bind=info >> 4, type=info & 0xf)
            else:
                defined[name] = dict(shndx=shndx, bind=info >> 4, type=info & 0xf)
        return defined, undef

    def _sym_name(self, symtab_idx, sym):
        st = self._raw[symtab_idx]
        strt = self._raw[st[4]]
        so = st[2] + sym * 24
        nameoff, = struct.unpack_from('<I', self.data, so)
        return self.cstr(strt[2] + nameoff, strt[2] + strt[3]), st, sym

    def exports(self):
        """返回 {name: (crc, type)}。

        .ko 是 ET_REL：kernel_symbol 的三个 prel32 字段在重定位前全为 0，
        导出名只能从 .rela___ksymtab{,_gpl} 里取——每个 12 字节项对应 3 条
        R_AARCH64_PREL32 重定位，第 2 条（项内偏移 +4，name_offset 字段）指向
        __ksymtab_strings 里的名字符号，其 st_value 是相对该节起点的偏移。
        """
        out = {}
        for tname, ctype in (('__ksymtab', 'EXPORT_SYMBOL'), ('__ksymtab_gpl', 'EXPORT_SYMBOL_GPL')):
            t = self.sec(tname)
            if not t or t['size'] == 0:
                continue
            kname = tname.replace('__ksymtab', '__kcrctab')
            k = self.sec(kname)
            entsize = t['entsize'] or 12
            if t['size'] % entsize:
                raise ParseError(f'{self.path}: {tname} 大小 {t["size"]} 不是 {entsize} 的整数倍')
            n = t['size'] // entsize
            if not k or k['size'] < n * 4:
                raise ParseError(f'{self.path}: {kname} 大小 {k["size"] if k else "缺"} 不足以对应 {n} 个导出')
            rela = None
            for sname, s in self.sections.items():
                if s['type'] == SHT_RELA and s['info'] == t['idx']:
                    rela = s
                    break
            if not rela:
                raise ParseError(f'{self.path}: 找不到针对 {tname} 的 .rela 节')
            # 项内偏移 → 名字
            name_at = {}
            cnt = rela['size'] // 24
            for i in range(cnt):
                q = rela['off'] + i * 24
                off, info, addend = struct.unpack_from('<QQq', self.data, q)
                field = off % entsize
                if field != 4:
                    continue
                sym = info >> 32
                _, st, _ = self._sym_name(rela['link'], sym)
                # 名字重定位指向 __ksymtab_strings 的节符号（st_value=0），
                # 字符串在节内的偏移在 r_addend 里。
                so = st[2] + sym * 24
                _, _, _, shndx, value, _ = struct.unpack_from('<IBBHQQ', self.data, so)
                strsec = self._raw[shndx]
                start = strsec[2] + value + addend
                name_at[off - 4] = self.cstr(start, strsec[2] + strsec[3])
            for i in range(n):
                base = i * entsize
                name = name_at.get(base)
                if name is None:
                    raise ParseError(f'{self.path}: {tname} 第 {i} 项没有 name_offset 重定位')
                crc, = struct.unpack_from('<I', self.data, k['off'] + i * 4)
                out[name] = (crc, ctype)
        return out
    def versions(self):
        """__versions：6.6 arm64 为 64 字节/项（8 字节 crc + 56 字节 name）。"""
        s = self.sec('__versions')
        if not s:
            raise ParseError(f'{self.path}: 缺 __versions 节（CONFIG_MODVERSIONS 未开？）')
        # arm64 的 unsigned long 是 8 字节：8 字节 crc + 56 字节 name = 64；
        # 32 位布局是 4 字节 crc + 56 字节 name = 60。crc 之后的 name 起点随布局变。
        for entsize, crc_off in ((64, 8), (60, 4)):
            if s['size'] % entsize:
                continue
            n = s['size'] // entsize
            ok = True
            items = []
            for i in range(n):
                p = s['off'] + i * entsize
                crc = struct.unpack_from('<I', self.data, p)[0]
                raw = self.data[p + crc_off:p + entsize]
                nm = raw.split(b'\0', 1)[0]
                if nm and not all(32 <= c < 127 for c in nm):
                    ok = False
                    break
                items.append((nm.decode('ascii', 'replace'), crc))
            if ok:
                return dict(items), entsize
        raise ParseError(f'{self.path}: __versions 大小 {s["size"]} 既不匹配 64 也不匹配 60 字节/项，或名字不可打印')

    def pac_note(self):
        s = self.sec('.note.gnu.property')
        if not s:
            return False, 'no .note.gnu.property'
        p, end = s['off'], s['off'] + s['size']
        while p + 12 <= end:
            nsz, dsz, ntype = struct.unpack_from('<III', self.data, p)
            p += 12
            name = self.data[p:p + nsz].split(b'\0', 1)[0]
            p += (nsz + 3) & ~3
            d = self.data[p:p + dsz]
            p += (dsz + 3) & ~3
            if ntype == NT_GNU_PROPERTY_TYPE_0 and name == b'GNU':
                q = 0
                while q + 8 <= len(d):
                    pt, psz = struct.unpack_from('<II', d, q)
                    q += 8
                    if pt == GNU_PROPERTY_AARCH64_FEATURE_1_AND:
                        val, = struct.unpack_from('<I', d, q)
                        if val & GNU_PROPERTY_AARCH64_FEATURE_1_PAC:
                            return True, 'PAC set'
                        return False, f'GNU_PROPERTY_AARCH64_FEATURE_1_AND=0x{val:x} without PAC'
                    q += (psz + 7) & ~7
        return False, 'no AARCH64_FEATURE_1_AND property'


def parse_tsv(path, ncols_min=2):
    out = {}
    for lineno, line in enumerate(Path(path).read_text(encoding='utf-8').splitlines(), 1):
        line = line.rstrip()
        if not line or line.startswith('#'):
            continue
        parts = line.split('\t')
        if len(parts) < ncols_min:
            raise ParseError(f'{path}:{lineno}: 不是 TSV：{line!r}')
        try:
            crc = int(parts[0], 16)
        except ValueError:
            raise ParseError(f'{path}:{lineno}: CRC 不是十六进制：{parts[0]!r}')
        out[parts[1]] = crc
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('ko', help='oplus_bsp_hybridswap_zram.ko')
    ap.add_argument('--exports', default='other_patch/lz4kds/abi/exported_symbol_crc.tsv')
    ap.add_argument('--reference', default='other_patch/lz4kds/abi/device_crc_reference.tsv')
    ap.add_argument('--zsmalloc-symvers', default='other_patch/lz4kds/driver/hybridswap_zram/Module.symvers.zsmalloc')
    ap.add_argument('--build-symvers', default=None, help='本次构建的 out/vmlinux.symvers（可选）')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    results = []

    def gate(gid, ok, detail=''):
        results.append(dict(gate=gid, pass_=bool(ok), detail=detail))

    try:
        ko = Ko(args.ko)
        mi = ko.modinfo()
        defined, undef = ko.symbols()
        exp = ko.exports()
        ver, ver_entsize = ko.versions()
    except (OSError, ParseError, struct.error) as exc:
        print(f'::error::{exc}', file=sys.stderr)
        return 2

    # G1
    ok1 = ko.e_machine == EM_AARCH64 and ko.e_type == ET_REL
    gate('G1', ok1, f'e_machine={ko.e_machine} e_type={ko.e_type}' + ('' if ok1 else ' (期望 183 / 1)'))

    # G2
    vm = (mi.get('vermagic') or [''])[0]
    parts = vm.split(' ', 1)
    flags = parts[1] if len(parts) > 1 else ''
    ok2 = vm.startswith(VERMAGIC_PREFIX) and flags == VERMAGIC_FLAGS
    gate('G2', ok2, f'vermagic={vm!r}' + ('' if ok2 else f' (期望前缀 {VERMAGIC_PREFIX!r} + 标志串 {VERMAGIC_FLAGS!r})'))

    # G3
    lic = (mi.get('license') or [''])[0]
    ok3 = 'GPL' in lic
    gate('G3', ok3, f'license={lic!r}')

    # G4
    dep = (mi.get('depends') or [''])[0]
    ok4 = dep == MUST_DEPENDS
    gate('G4', ok4, f'depends={dep!r}' + ('' if ok4 else f' (期望恰好 {MUST_DEPENDS!r})'))

    # G5
    try:
        want = parse_tsv(args.exports)
    except (OSError, ParseError) as exc:
        print(f'::error::{exc}', file=sys.stderr)
        return 2
    errs5 = []
    for s in REQUIRED_EXPORTS_GPL:
        if s not in exp:
            errs5.append(f'{s}: 缺失')
            continue
        crc, ctype = exp[s]
        if ctype != 'EXPORT_SYMBOL_GPL':
            errs5.append(f'{s}: 导出类型 {ctype}，期望 EXPORT_SYMBOL_GPL')
        if s in want and want[s] != crc:
            errs5.append(f'{s}: CRC 0x{crc:08x}，期望 0x{want[s]:08x}')
    for s in want:
        if s not in exp:
            errs5.append(f'{s}: 参考表要求但未导出')
    # 多出参考表以外的导出不算失败（新增导出不应被拦），但要可见
    extra = sorted(set(exp) - set(want))
    extra_warn = f'；WARN 多出参考表以外的导出 {extra}' if extra else ''
    gate('G5', not errs5, '; '.join(errs5) if errs5 else f'{len(exp)} 个导出全部匹配 ({exp[REQUIRED_EXPORTS_GPL[0]][0]:#010x} …)' + extra_warn)

    # G6
    miss6 = [s for s in REQUIRED_LZ4KDS_SYMS if s not in defined]
    gate('G6', not miss6, f'缺失 {miss6}' if miss6 else f'{len(REQUIRED_LZ4KDS_SYMS)} 个 LZ4KDS 功能符号全部定义')

    # G7
    parms = {p.split(':', 1)[0] for p in mi.get('parm', [])}
    miss7 = [p for p in REQUIRED_PARAMS if p not in parms]
    gate('G7', not miss7, f'缺失 {miss7}' if miss7 else f'{len(REQUIRED_PARAMS)} 个模块参数齐全')

    # G8
    try:
        ref = parse_tsv(args.reference)
        zs = parse_tsv(args.zsmalloc_symvers)
        build = parse_tsv(args.build_symvers) if args.build_symvers else {}
    except (OSError, ParseError) as exc:
        print(f'::error::{exc}', file=sys.stderr)
        return 2
    imported = [s for s in undef if s != 'module_layout' and not s.startswith(('__ksymtab_', '__kcrctab_'))]
    errs8 = []
    for s in sorted(imported):
        if s not in ver:
            errs8.append(f'{s}: 不在 __versions')
            continue
        crc = ver[s]
        if crc == 0:
            errs8.append(f'{s}: CRC 为 0')
            continue
        for src, table in (('device_crc_reference', ref), ('zsmalloc.symvers', zs), ('build.symvers', build)):
            if s in table:
                if table[s] != crc:
                    errs8.append(f'{s}: CRC 0x{crc:08x}，{src} 为 0x{table[s]:08x}')
                break
        else:
            errs8.append(f'{s}: 在参考来源中都找不到' + ('' if args.build_symvers else '（未提供 --build-symvers）'))
    nchecked = sum(1 for s in imported if s in ref or s in zs or s in build)
    gate('G8', not errs8, '; '.join(errs8[:15]) + (f' …（共 {len(errs8)} 条）' if len(errs8) > 15 else '') if errs8 else f'{len(imported)} 个导入符号 CRC 全部一致（已比对 {nchecked}，__versions {ver_entsize}B/项）')

    # G9
    ok9, why = ko.pac_note()
    gate('G9', ok9, why)

    allok = all(r['pass_'] for r in results)
    if args.json:
        print(json.dumps(dict(ko=str(args.ko), ok=allok, gates=results), ensure_ascii=False, indent=1))
    else:
        for r in results:
            print(f"{'PASS' if r['pass_'] else 'FAIL'} {r['gate']}: {r['detail']}")
        print('门禁结论: ' + ('全部通过' if allok else '存在失败项，不得刷入'))
    return 0 if allok else 1


if __name__ == '__main__':
    sys.exit(main())