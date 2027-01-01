#!/system/bin/sh
# ZRAMPanel WebUI 后端。
#
# 全部子命令只输出「key=value」纯文本，解析交给前端——不在 JS 里拼 shell。
#
#   webui.sh status              zram 运行状态 + 配置 + 驱动来源
#   webui.sh swapinfo            压缩率 / HybridSwap / 内存概要
#   webui.sh apply <mb> <algo>   写 ko_params（重启生效）
#   webui.sh vm <key> <val>      写一条 VM 参数（重启生效）
#   webui.sh vmclear <key>       清掉一条 VM 参数（恢复不动它）

MOD=${MODPATH:-/data/adb/modules/zramx}
Z=/sys/block/zram0
MODSYS=/sys/module/oplus_bsp_hybridswap_zram
SWAPS=/proc/swaps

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

# 就地改一个键：存在就替换，不存在就追加。注释和别的键原样保留。
param_set() {
	_k=$1
	_v=$2
	[ -f "$PARAMS" ] || { echo "REFUSE_NOFILE"; return 1; }
	_tmp=$PARAMS.tmp
	if grep -q "^$_k=" "$PARAMS" 2>/dev/null; then
		awk -v k="$_k" -v v="$_v" -F= '$1 == k { print k "=" v; next } { print }' "$PARAMS" >"$_tmp"
	else
		cp "$PARAMS" "$_tmp"
		printf '%s=%s\n' "$_k" "$_v" >>"$_tmp"
	fi
	if [ -s "$_tmp" ] && cp "$_tmp" "$PARAMS"; then
		rm -f "$_tmp"
	else
		rm -f "$_tmp"
		echo "REFUSE_WRITE"
		return 1
	fi
}

cur_algo() {
	sed -n 's/.*\[\([^]]*\)\].*/\1/p' "$Z/comp_algorithm" 2>/dev/null | head -1
}

cur_mb() {
	_d=$(cat "$Z/disksize" 2>/dev/null)
	case "$_d" in ''|*[!0-9]*) echo 0; return ;; esac
	# mksh 的 $(( )) 是 32 位有符号，17GB 会溢出成 0；必须走 awk 的 64 位浮点
	echo "$_d" | awk '{printf "%d", $1 / 1048576}'
}

# 自带驱动才有 zram_algo 参数，厂商那版没有。
driver_name() {
	if [ -e "$MODSYS/parameters/zram_algo" ]; then
		echo "LZ4KDS"
	elif [ -e "$MODSYS" ]; then
		echo "vendor"
	else
		echo "none"
	fi
}

# mm_stat 三个量的口径必须分清（前端按这个算压缩比）：
#   orig_data_size   未压缩数据量 —— 写进 swap 的页的原始大小
#   compr_data_size  压缩后数据量 —— 真实压缩比的分母
#   mem_used         zram 实际吃掉的物理内存（压缩页 + 元数据）
# 占用率只能用 orig/disksize；拿 mem_used 比 disksize 是两个量纲相除。
read_mm() {
	_s=$(cat "$Z/mm_stat" 2>/dev/null)
	if [ -n "$_s" ]; then
		# shell 的 set -- 拆词比 awk 少一次 fork
		set -- $_s
		echo "orig=${1:-0}"
		echo "compr=${2:-0}"
		echo "memused=${3:-0}"
	else
		echo "orig=0"
		echo "compr=0"
		echo "memused=0"
	fi
}

cmd_status() {
	echo "driver=$(driver_name)"
	echo "algo=$(cur_algo)"
	echo "size_mb=$(cur_mb)"
	echo "disksize=$(cat "$Z/disksize" 2>/dev/null)"
	echo "cfg_algo=$(param_get ALGO)"
	echo "cfg_size=$(param_get SIZE_MB)"
	echo "cfg_stock=$(param_get STOCK)"
	echo "avail=$(cat "$Z/comp_algorithm" 2>/dev/null)"
	echo "vm_swappiness=$(param_get VM_SWAPPINESS)"
	echo "vm_watermark=$(param_get VM_WATERMARK_SCALE_FACTOR)"
	echo "vm_minfree=$(param_get VM_MIN_FREE_KBYTES)"
	echo "live_swappiness=$(cat /proc/sys/vm/swappiness 2>/dev/null)"
	echo "live_watermark=$(cat /proc/sys/vm/watermark_scale_factor 2>/dev/null)"
	echo "live_minfree=$(cat /proc/sys/vm/min_free_kbytes 2>/dev/null)"
	echo "swap_used=$(awk '/zram0/ {print $4}' "$SWAPS" 2>/dev/null)"
	echo "swap_total=$(awk '/zram0/ {print $3}' "$SWAPS" 2>/dev/null)"
	for _p in selftest_codec selftest_io; do
		_v=$(cat "$MODSYS/parameters/$_p" 2>/dev/null)
		[ -n "$_v" ] && echo "$_p=$_v"
	done
	echo "sddc=$([ -f "$Z/sddc_stat" ] && echo 1 || echo 0)"
	# sddc_stat 格式为 "key: value"，enabled 字段才是 SDDC 真开关
	if [ -f "$Z/sddc_stat" ]; then
		awk -F': *' '
			$1 == "enabled"             { printf "sddc_enabled=%s\n", $2 }
			$1 == "aliases"             { printf "sddc_aliases=%s\n", $2 }
			$1 == "deltas"              { printf "sddc_deltas=%s\n", $2 }
			$1 == "saved_bytes"         { printf "sddc_saved_kb=%.0f\n", $2 / 1024 }
			$1 == "conversion_failures" { printf "sddc_conv_fail=%s\n", $2 }
			$1 == "decode_failures"     { printf "sddc_dec_fail=%s\n", $2 }
			$1 == "integrity_checks"       { printf "sddc_int_checks=%s\n", $2 }
			$1 == "integrity_failures"     { printf "sddc_int_fail=%s\n", $2 }
			$1 == "integrity_skipped"      { printf "sddc_int_skip=%s\n", $2 }
			' "$Z/sddc_stat" 2>/dev/null
	fi
	echo "hswap=$([ -f "$Z/hybridswap_vmstat" ] && echo 1 || echo 0)"
	echo "early_log=$(grep -c . "$STAGE/early.log" 2>/dev/null || echo 0)"
	echo "disable_pending=$([ -f "$STAGE/disable_pending" ] && echo 1 || echo 0)"
}

cmd_swapinfo() {
	read_mm
	# 内存概要：只取前端要用的四项
	awk '
		/^MemTotal:/  { printf "mem_total=%d\n", $2 }
		/^MemFree:/   { printf "mem_free=%d\n", $2 }
		/^MemAvailable:/ { printf "mem_avail=%d\n", $2 }
		/^SwapTotal:/ { printf "swap_total_kb=%d\n", $2 }
	' /proc/meminfo 2>/dev/null
	# HybridSwap 在不在干活，看 vmstat 计数。全 0 说明这套机制没被用上。
	if [ -f "$Z/hybridswap_vmstat" ]; then
		awk '$1 == "swapd_wakeup" || $1 == "swapd_swapout" || $1 == "swapd_shrink_anon" {
			printf "hs_%s=%s\n", $1, $2
		}' "$Z/hybridswap_vmstat" 2>/dev/null
	fi
}

cmd_apply() {
	_mb=$2
	_algo=$3
	case "$_mb" in
	'' | 0* | *[!0-9]*) echo "REFUSE_INVALID_SIZE"; exit 1 ;;
	esac
	case "$_algo" in
	lz4kds | lz4kd | off) : ;;
	*) echo "REFUSE_INVALID_ALGO"; exit 1 ;;
	esac
	param_set SIZE_MB "$_mb" || exit 1
	param_set ALGO "$_algo" || exit 1
	echo "OK"
}

# VM 参数白名单：只放行这三个，避免面板被当成任意 sysfs 写入口。
cmd_vm() {
	_k=$2
	_v=$3
	case "$_k" in
	VM_SWAPPINESS | VM_WATERMARK_SCALE_FACTOR | VM_MIN_FREE_KBYTES) : ;;
	*) echo "REFUSE_INVALID_KEY"; exit 1 ;;
	esac
	case "$_v" in
	'' | *[!0-9]*) echo "REFUSE_INVALID_VALUE"; exit 1 ;;
	esac
	param_set "$_k" "$_v" || exit 1
	echo "OK"
}

cmd_vmclear() {
	_k=$2
	case "$_k" in
	VM_SWAPPINESS | VM_WATERMARK_SCALE_FACTOR | VM_MIN_FREE_KBYTES) : ;;
	*) echo "REFUSE_INVALID_KEY"; exit 1 ;;
	esac
	param_set "$_k" "" || exit 1
	echo "OK"
}

case "$1" in
status)   cmd_status ;;
swapinfo) cmd_swapinfo ;;
apply)    cmd_apply "$@" ;;
vm)       cmd_vm "$@" ;;
vmclear)  cmd_vmclear "$@" ;;
*) echo "REFUSE_UNKNOWN_CMD" ;;
esac
