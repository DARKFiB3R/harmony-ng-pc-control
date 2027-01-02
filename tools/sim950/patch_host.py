from pathlib import Path
import sys,re
r=Path(sys.argv[1])
h=Path('host.c')
s=h.read_text()
s=s.replace('    packet(buf);','    discarded++;').replace('ssize_t sim_rf_write(', 'static unsigned discarded;\nssize_t sim_rf_write(')
assert 'discarded++' in s
# Keep the simulator's RF, update, power and settings side effects stubbed.
src=(r/'remote_ui_settings_actions.c').read_text()
a=src.index('void execute_settings_action(')
def view(name):
    i=src.index('    if (g_settings_subview == SETTINGS_VIEW_'+name+') {',a)
    j=src.index('\n    }',i)+6
    return src[i:j]
logic=view('CATEGORIES')+'\n'+view('SYSTEM')
logic+=r'''
    if(g_settings_subview==SETTINGS_VIEW_DISPLAY && idx==SETTINGS_DISPLAY_THEME){g_settings_subview=SETTINGS_VIEW_THEME_SCHEDULE;g_selected_sub_item=0;} else if(g_settings_subview==SETTINGS_VIEW_POWER && idx==SETTINGS_POWER_SUSPEND_ITEM){
        g_settings_subview=SETTINGS_VIEW_SUSPEND;g_selected_sub_item=0;
    } else if(g_settings_subview==SETTINGS_VIEW_THEME_SCHEDULE && (idx==1||idx==2)){
        settings_open_theme_picker(idx==SETTINGS_COLOUR?THEME_PICK_COLOUR:THEME_PICK_GRAPHIC);
    } else if(g_settings_subview==SETTINGS_VIEW_UPDATE){
        show_notice("Update blocked offline",1200);
    } else show_notice("Offline preview",1000);
'''
i=s.index('void execute_settings_action(')
j=s.index('API void setup(',i)
s=s[:i]+'void execute_settings_action(int idx){\n    g_screen_dirty=true;\n'+logic+'\n}\n'+s[j:]
s=s.replace('return -1; /* stub */','return -1; /* stub */')
h.write_text(s)
conf=r/'remote_config.c'
s=conf.read_text().replace('fopen(SETTINGS_CONFIG_FILE, "r")','fopen("./data/remote_settings.conf", "r")')
conf.write_text(s)
