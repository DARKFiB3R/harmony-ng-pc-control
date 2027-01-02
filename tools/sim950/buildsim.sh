set -eu
cd "$2/sim"
S="$1/payload/source"
R="$S/remote"
H="$1/tools/remote_render"
T="$1/tools/remote_simulator"
cp "$T/host.c" host.c
sed -i 's/#include <emscripten\/emscripten.h>/#define EMSCRIPTEN_KEEPALIVE\n#define EM_JS(ret,name,args,...) static ret name args {}/;s#\.root="/r"#.root="."#;s/int main(void) { return 0; }//' host.c
sed -i '/    \/\* The virtual Hub/,/^#endif/{ /^#endif/!d; }' host.c
python3 ../patch_host.py "$R"
sed -i "1i#undef execute_settings_action" host.c
cat ../driver.c >>host.c
flags=(-DSIM_SETTINGS_ITEM_XY -O1 -w -ffunction-sections -fdata-sections -I"$S" -I"$R" -I"$H" -I"$T/compat" -fcommon)
rf=(-Dwrite=sim_rf_write -Dopen=sim_no_device)
for fn in build_combined_activity_sequence rf_send_{help_request,help_answer,fix_request,sleep_request,pair_input,bt_pair_request,full_sync_request,sync_query} rf_{query_device_info,start_pairing,stop_pairing,unpair,unpair_ask_hub,unpair_allowed} send_{remote_config_backup,version_report}_rf; do
    rf+=("-D$fn=unused_$fn")
done
gcc "${flags[@]}" -Dclock_gettime=sim_clock_gettime -c "$R/remote_state.c" -o state.o
gcc "${flags[@]}" -Dopen=sim_no_device -c "$R/remote_input.c" -o input.o
gcc "${flags[@]}" "${rf[@]}" -c "$R/remote_rf.c" -o rf.o
sources=("$R"/remote_{ui_settings_actions,transition,fb,config,ui,ui_activities,ui_devices,ui_numpad,ui_favorites,ui_gestures,ui_settings,nav,ui_pairing,ui_menu,ui_help,ui_sleep,ui_activity,link,rf_ota,i18n,theme,ui_scroll}.c "$S"/{remote_stock_icons,sha256,cJSON}.c "$H/render_state.c" host.c state.o input.o rf.o)
for f in "$R"/remote_{ui_netpair,layouts,ui_btpair,ui_steps,ui_fixes,ha,ui_now_playing}.c; do if test -f "$f"; then sources+=("$f"); fi; done
gcc "${flags[@]}" -Dexecute_settings_action=offline_discard_settings_action -Dtime=sim_time "${sources[@]}" -Wl,--gc-sections -lm -lpthread -o sim950
