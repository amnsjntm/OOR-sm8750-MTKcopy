#!/system/bin/sh
# 命令行版状态查看与参数设置（不开 WebUI 也能用）。
#
#   sh zram.sh                 看状态
#   sh zram.sh log             看 early-init 日志
#   sh zram.sh algo <名>       改下次开机用的算法（lz4kds|lz4kd|off）
#   sh zram.sh size <MiB>      改下次开机用的容量
#   sh zram.sh stock           下次开机不接管，走厂商驱动
#   sh zram.sh ours            下次开机接管
#   sh zram.sh vm <key> <val>  设一条 VM 参数（swappiness|watermark|minfree）
#   sh zram.sh vmclear <key>   清掉一条 VM 参数

MOD=${MODPATH:-/data/adb/modules/zramx}
Z=/sys/block/zram0
MODSYS=/sys/module/oplus_bsp_hybridswap_zram

stage_dir() {
	for _d in /metadata/vold/ksu/zramx /metadata/watchdog/ksu/zramx /metadata/ksu/zramx; do
		[ -d "$_d" ] && { echo "$_d"; return 0; }
	done
	echo /metadata/vold/ksu/zramx
}
STAGE=$(stage_dir)
PARAMS=$STAGE/ko_params

param_get() {
	awk -F= -v k="$1" '$1 == k { sub(/^[^=]*=/, ""); print; exit }' "$PARAMS" 2>/dev/null
}

cur_algo() {
	sed -n 's/.*\[\([^]]*\)\].*/\1/p' "$Z/comp_algorithm" 2>/dev/null | head -1
}

cur_mb() {
	_d=$(cat "$Z/disksize" 2>/dev/null)
	case "$_d" in '' | *[!0-9]*) echo 0; return ;; esac
	# mksh 的 $(( )) 是 32 位有符号，17GB 会溢出成 0；必须走 awk 的 64 位浮点
	echo "$_d" | awk '{printf "%d", $1 / 1048576}'
}

driver_name() {
	if [ -e "$MODSYS/parameters/zram_algo" ]; then
		echo "LZ4KDS + SDDC"
	elif [ -e "$MODSYS" ]; then
		echo "厂商"
	else
		echo "未加载"
	fi
}

# 就地改一个键：存在就替换，不存在就追加。注释和别的键原样保留。
write_param() {
	_k=$1
	_v=$2
	[ -f "$PARAMS" ] || { echo "参数文件不存在: $PARAMS"; exit 1; }
	if grep -q "^$_k=" "$PARAMS" 2>/dev/null; then
		awk -v k="$_k" -v v="$_v" -F= '$1 == k { print k "=" v; next } { print }' "$PARAMS" >"$PARAMS.tmp"
	else
		cp "$PARAMS" "$PARAMS.tmp"
		printf '%s=%s\n' "$_k" "$_v" >>"$PARAMS.tmp"
	fi
	if [ -s "$PARAMS.tmp" ] && cp "$PARAMS.tmp" "$PARAMS"; then
		rm -f "$PARAMS.tmp"
		echo "已写入 $_k=$_v"
	else
		rm -f "$PARAMS.tmp"
		echo "写入失败"
		exit 1
	fi
}

show() {
	echo "== 驱动"
	echo "当前 : $(driver_name)"
	if [ "$(param_get STOCK)" = "1" ]; then
		echo "下次开机 : 不接管（ko_params 里 STOCK=1）"
	else
		echo "下次开机 : 接管，算法 $(param_get ALGO)，容量 $(param_get SIZE_MB) MiB"
	fi
	echo "参数 : $PARAMS"

	echo "== 运行状态"
	echo "容量 : $(cur_mb) MiB"
	echo "算法 : $(cur_algo)"
	echo "swap : $(grep zram0 /proc/swaps 2>/dev/null | awk '{print $4" kB used / "$3" kB total"}')"
	for p in selftest_codec selftest_io; do
		v=$(cat "$MODSYS/parameters/$p" 2>/dev/null)
		[ -n "$v" ] && echo "$p : $v"
	done

	echo "== VM 参数（配置 / 当前）"
	_c=$(param_get VM_SWAPPINESS); [ -n "$_c" ] || _c="(不动)"
	echo "swappiness             : $_c / $(cat /proc/sys/vm/swappiness 2>/dev/null)"
	_c=$(param_get VM_WATERMARK_SCALE_FACTOR); [ -n "$_c" ] || _c="(不动)"
	echo "watermark_scale_factor : $_c / $(cat /proc/sys/vm/watermark_scale_factor 2>/dev/null)"
	_c=$(param_get VM_MIN_FREE_KBYTES); [ -n "$_c" ] || _c="(不动)"
	echo "min_free_kbytes        : $_c / $(cat /proc/sys/vm/min_free_kbytes 2>/dev/null)"

	_s=$(cat "$Z/mm_stat" 2>/dev/null)
	if [ -n "$_s" ]; then
		set -- $_s
		echo "== 压缩"
		echo "原始 ${1:-0} B / 压缩后 ${2:-0} B / 实际占用 ${3:-0} B"
	fi
}

case "$1" in
algo)
	case "$2" in
	lz4kds | lz4kd | off) write_param ALGO "$2" ;;
	*) echo "算法只能是 lz4kds / lz4kd / off"; exit 1 ;;
	esac
	;;
size)
	case "$2" in
	'' | 0* | *[!0-9]*) echo "容量必须是十进制数字，且不能有前导零"; exit 1 ;;
	*) write_param SIZE_MB "$2" ;;
	esac
	;;
stock)  write_param STOCK 1 ;;
ours)   write_param STOCK 0 ;;
vm)
	case "$2" in
	swappiness) _k=VM_SWAPPINESS ;;
	watermark)  _k=VM_WATERMARK_SCALE_FACTOR ;;
	minfree)    _k=VM_MIN_FREE_KBYTES ;;
	*) echo "VM 参数只能是 swappiness / watermark / minfree"; exit 1 ;;
	esac
	# 与 webui.sh / early.sh 一致：非空值必须是纯数字
	if [ -n "$3" ]; then
		case "$3" in
		*[!0-9]*) echo "VM 参数值只能是纯数字（或留空表示不动它）"; exit 1 ;;
		esac
	fi
	write_param "$_k" "$3"
	;;
vmclear)
	case "$2" in
	swappiness) write_param VM_SWAPPINESS "" ;;
	watermark)  write_param VM_WATERMARK_SCALE_FACTOR "" ;;
	minfree)    write_param VM_MIN_FREE_KBYTES "" ;;
	*) echo "VM 参数只能是 swappiness / watermark / minfree"; exit 1 ;;
	esac
	;;
log)
	if [ -f "$STAGE/early.log" ]; then cat "$STAGE/early.log"; else echo "没有 early.log（还没开过机？）"; fi
	;;
'') show ;;
*)
	echo "未知命令: $1"
	sed -n '2,12p' "$0"
	exit 1
	;;
esac
