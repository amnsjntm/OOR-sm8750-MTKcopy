#!/system/bin/sh
# 卸载：撤掉 /metadata 下的接管目录，厂商 modprobe 下次开机装回原厂那份。
#
# 驱动是 early-init 用 bind mount + insmod 装的，没写任何分区，所以这里只需要
# 删文件并让 initrc 刷新——重启后厂商原厂驱动自然回来。

for d in /metadata/vold/ksu/zramx /metadata/watchdog/ksu/zramx /metadata/ksu/zramx; do
	[ -d "$d" ] && rm -rf "$d"
done

/data/adb/ksud initrc refresh 2>/dev/null

exit 0
