#!/system/bin/sh
# early-init 已经在 /data 挂载前完成了 KO 接管与 VM 落定，这里不再改任何参数。
# 保留这个入口只为把 early.log 从 /metadata 复制一份到模块目录，方便在 WebUI 里看。
MOD=${MODPATH:-/data/adb/modules/zramx}

for d in /metadata/vold/ksu/zramx /metadata/watchdog/ksu/zramx /metadata/ksu/zramx; do
	[ -d "$d" ] || continue
	for f in early.log early.previous.log; do
		[ -f "$d/$f" ] && cp -f "$d/$f" "$MOD/$f" 2>/dev/null
	done
	break
done
exit 0
