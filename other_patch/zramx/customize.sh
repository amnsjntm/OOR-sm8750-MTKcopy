#!/system/bin/sh
# 安装：把 early.sh 与 KO 放到 /metadata（early-init 时 /data 还没挂载）。
set -eu

MODPATH=${MODPATH:-/data/adb/modules/zramx}

abort() {
	ui_print "! $*"
	abort "! 安装中止"
}

# ksud 的 early-init 目录随 uapi 版本变：uapi 6 起用 /metadata/vold/ksu。
STAGE=""
for d in /metadata/vold/ksu /metadata/watchdog/ksu /metadata/ksu; do
	if [ -d "$d" ]; then STAGE="$d/zramx"; break; fi
done
[ -n "$STAGE" ] || abort "找不到 KernelSU 的 early-init 目录，模块无法接管驱动"

ui_print "- 接管目录: $STAGE"
mkdir -p "$STAGE" || abort "无法创建 $STAGE"

cp -f "$MODPATH/early.sh" "$STAGE/early.sh" || abort "无法复制 early.sh"
cp -f "$MODPATH/payload/oplus_bsp_hybridswap_zram.ko" "$STAGE/oplus_bsp_hybridswap_zram.ko" || abort "无法复制 KO"
cp -f "$MODPATH/payload/ko_params" "$STAGE/ko_params" || abort "无法复制 ko_params"

chmod 0700 "$STAGE" "$STAGE/early.sh"
chmod 0600 "$STAGE/oplus_bsp_hybridswap_zram.ko" "$STAGE/ko_params"
chcon u:object_r:system_file:s0 "$STAGE" "$STAGE/early.sh" \
	"$STAGE/oplus_bsp_hybridswap_zram.ko" "$STAGE/ko_params" 2>/dev/null || true

for f in customize.sh post-fs-data.sh service.sh uninstall.sh zram.sh webroot/webui.sh; do
	[ -f "$MODPATH/$f" ] && chmod 0755 "$MODPATH/$f"
done

# init 只认绝对路径，把实际用到的那个目录写进 early.rc。
printf 'on early-init\n    exec u:r:ksu:s0 root -- /system/bin/sh %s/early.sh\n' \
	"$STAGE" > "$MODPATH/initrc/early.rc" || abort "无法生成 early.rc"

ui_print "- 已装好，重启后生效"
ui_print "- WebUI：模块列表 → ZRAMPanel → 打开"
