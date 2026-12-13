#!/system/bin/sh
# 开机完成后核对 zram0 是否真的跑在我们自己的驱动上。
#
# 正常路径是 early-init 先装 oplus_bsp_zsmalloc、再 insmod 模块自带的 KO，
# 厂商 modprobe 随后跳过同名模块。这里只做核对与失败善后，不碰 zram 参数——
# 参数改写全部在 early-init 完成，那是最干净的时机。

MOD=${MODPATH:-/data/adb/modules/zramx}

stage_dir() {
	for _d in /metadata/vold/ksu/zramx /metadata/watchdog/ksu/zramx /metadata/ksu/zramx; do
		[ -d "$_d" ] && { echo "$_d"; return 0; }
	done
	echo /metadata/vold/ksu/zramx
}
STAGE=$(stage_dir)

LOG=$MOD/selftest.log
if ! ( : >>"$LOG" ) 2>/dev/null; then
	LOG=/dev/null
fi

ALGO_SYS=/sys/block/zram0/comp_algorithm
DISKSIZE=/sys/block/zram0/disksize
SWAPS=/proc/swaps

log() { echo "$*" >>"$LOG" 2>/dev/null; }

# 日志只留最近 60 行。LOG 落到 /dev/null 时不能截断，那会在 /dev 里留下 null.tmp。
trim() {
	[ "$LOG" = "/dev/null" ] && return 0
	tail -60 "$LOG" >"$LOG.tmp" 2>/dev/null && mv -f "$LOG.tmp" "$LOG"
}

cur_algo() {
	sed -n 's/.*\[\([^]]*\)\].*/\1/p' "$ALGO_SYS" 2>/dev/null | head -1
}

param_get() {
	awk -F= -v k="$1" '$1 == k { sub(/^[^=]*=/, ""); print; exit }' "$STAGE/ko_params" 2>/dev/null
}

# 等 sys.boot_completed
i=0
while [ $i -lt 60 ]; do
	[ "$(getprop sys.boot_completed 2>/dev/null)" = "1" ] && break
	sleep 2
	i=$((i + 1))
done

# 厂商脚本在开机 22 秒设容量并 swapon，33 秒还会再设一次。等两轮都过去再看。
i=0
while [ $i -lt 60 ]; do
	UP=$(cut -d. -f1 /proc/uptime 2>/dev/null)
	case "$UP" in
	"" | *[!0-9]*) UP=0 ;;
	esac
	[ "$UP" -ge 40 ] && break
	sleep 1
	i=$((i + 1))
done

NOW_ALGO=$(cur_algo)
NOW_DS=$(cat "$DISKSIZE" 2>/dev/null)
case "$NOW_DS" in '' | *[!0-9]*) NOW_DS=0 ;; esac
# mksh 的 $(( )) 是 32 位有符号，17GB 会溢出成 0；必须走 awk
NOW_MB=$(echo "$NOW_DS" | awk '{printf "%d", $1 / 1048576}')
ALGO_CFG=$(param_get ALGO)
SIZE_CFG=$(param_get SIZE_MB)
STOCK_CFG=$(param_get STOCK)

{
	echo "=== uptime=$(cut -d' ' -f1 /proc/uptime) build=$(getprop ro.build.version.incremental)"
	echo "早期 : $(grep -c . "$STAGE/early.log" 2>/dev/null) 行日志，见 $STAGE/early.log"
	echo "运行 : disksize=$NOW_DS ($NOW_MB MiB) comp=${NOW_ALGO:-无} 配置=${ALGO_CFG:-无} STOCK=${STOCK_CFG:-0}"
	echo "swap : $(grep zram0 "$SWAPS" 2>/dev/null)"
} >>"$LOG" 2>/dev/null

# early.sh 失败时会留下这个标记，模块就此停用，走厂商流程。
if [ -f "$STAGE/disable_pending" ]; then
	log "=== early-init 接管失败：$(cat "$STAGE/disable_pending" 2>/dev/null)"
	if /data/adb/ksud module disable zramx 2>/dev/null && /data/adb/ksud initrc refresh 2>/dev/null; then
		rm -f "$STAGE/disable_pending" 2>/dev/null
		log "=== 模块已停用，修正后在管理器里重新启用并重启"
	else
		log "=== 停用失败，保留标记"
	fi
	trim
	exit 0
fi

if [ "$STOCK_CFG" = "1" ]; then
	log "=== STOCK=1，按配置不接管"
	trim
	exit 0
fi

if ! grep -q '^oplus_bsp_hybridswap_zram ' /proc/modules 2>/dev/null; then
	log "=== 驱动没加载"
	trim
	exit 0
fi

# ---- 落定容量与算法 ----
# 时序真相：厂商脚本 init.kernel.post_boot-memory.sh 在 sys.boot_completed=1 时
# 已经 mkswap+swapon 过一次，容量 4-6GB、算法 lz4。所以这里必须重挂：
# 先 swapoff（否则内核禁止改 disksize），reset 清状态，设算法，设容量，再 mkswap+swapon。
# 这套顺序照搬 Easy_ZRAM 的实现——它在同机型上验证可用。
apply_zram() {
	_alg=$1
	_mb=$2
	DEV=/dev/block/zram0

	[ -b "$DEV" ] || { log "=== $DEV 不存在，跳过"; return 1; }

	# 安全检查：swap 已用量超过 1/4 时不 swapoff。
	# swapoff 会把已换出的页全拉回物理内存，用得多时必然 OOM。
	# 开机早期 swap 用得少，这是安全的；如果模块被延迟加载就跳过，宁可保持厂商设置也不炸机。
	_used=$(awk '/zram0/ {print $4}' /proc/swaps 2>/dev/null)
	_total=$(awk '/zram0/ {print $3}' /proc/swaps 2>/dev/null)
	case "$_used" in '' | *[!0-9]*) _used=0 ;; esac
	case "$_total" in '' | *[!0-9]*) _total=0 ;; esac
	if [ "$_total" -gt 0 ]; then
		# 判断"已用是否超过 1/4"：用 u*4 > t 的整数比较，避开 mksh 32 位溢出和 awk 浮点取整误差
		_over=$(awk -v u="$_used" -v t="$_total" 'BEGIN{print (u*4 > t) ? 1 : 0}')
		if [ "$_over" = "1" ]; then
			_pct=$(awk -v u="$_used" -v t="$_total" 'BEGIN{printf "%.1f", u*100/t}')
			log "=== swap 已用 ${_pct}%（${_used}K/${_total}K），超过 25% 不 swapoff，保留厂商设置"
			return 1
		fi
	fi

	# swapoff 可能因为没挂载而失败，不算错
	swapoff "$DEV" 2>/dev/null
	# reset 必须在改 disksize/算法之前，清掉旧状态
	echo 1 >/sys/block/zram0/reset 2>/dev/null

	if [ "$_alg" != "off" ]; then
		if ! echo "$_alg" >/sys/block/zram0/comp_algorithm 2>/dev/null; then
			log "=== 算法 $_alg 写入失败（驱动可能不支持），保留厂商值"
		fi
	fi

	# 容量单位用 M，与厂商脚本一致；0 表示不改（用驱动默认）
	if [ "$_mb" != "0" ]; then
		if ! echo "${_mb}M" >/sys/block/zram0/disksize 2>/dev/null; then
			log "=== 容量 ${_mb}M 写入失败"
			return 1
		fi
	fi

	mkswap "$DEV" >/dev/null 2>&1 || { log "=== mkswap 失败"; return 1; }
	# 与 Easy_ZRAM 一致：不带 -p，走内核默认优先级（实测得到 -2）
	swapon "$DEV" >/dev/null 2>&1 || { log "=== swapon 失败"; return 1; }
	# lmkd 按 swap 大小算水位，容量变了要让它重读，否则仍按旧容量判断
	stop lmkd 2>/dev/null
	start lmkd 2>/dev/null
	log "=== 已重挂 zram0：算法 $_alg 容量 ${_mb}M"
	return 0
}

# STOCK=1 时不碰任何参数（已在上面 return）
# ALGO=off 且 SIZE_MB=0 时也不碰，完全交给厂商
case "$ALGO_CFG" in
'' | off)
	case "$SIZE_CFG" in
	'' | 0)
		log "=== ALGO/SIZE 都没配，保留厂商设置"
		trim
		exit 0
		;;
	esac
	;;
esac

apply_zram "${ALGO_CFG:-off}" "${SIZE_CFG:-0}"

trim
exit 0
