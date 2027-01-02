
#include <fcntl.h>
#include <sys/prctl.h>
#include <linux/seccomp.h>
#include <linux/filter.h>
#include <sys/syscall.h>
#include <errno.h>
#include <stddef.h>
#define DENY(n) BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,__NR_##n,0,1), BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM)
static void isolate(void){
    struct sock_filter rules[]={
        BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(struct seccomp_data,nr)),
        DENY(socket),DENY(connect),DENY(socketpair),DENY(sendto),DENY(sendmsg),DENY(ioctl),
        DENY(execve),DENY(execveat),DENY(clone),DENY(fork),DENY(vfork),DENY(reboot),DENY(kill),
        DENY(unlink),DENY(unlinkat),DENY(rename),DENY(renameat),DENY(mkdir),DENY(mkdirat),
        DENY(truncate),DENY(ftruncate),DENY(creat),DENY(open),DENY(openat2),
        BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,__NR_openat,0,3),
        BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(struct seccomp_data,args[2])),
        BPF_JUMP(BPF_JMP|BPF_JSET|BPF_K,O_WRONLY|O_RDWR|O_CREAT|O_TRUNC,0,1),
        BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM),
        BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ALLOW)
    };
    struct sock_fprog program={sizeof(rules)/sizeof(*rules),rules};
    if(prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0)||prctl(PR_SET_SECCOMP,SECCOMP_MODE_FILTER,&program)) _exit(50);
}
static void advance_by(int duration){
    if(duration<0)return; if(duration>10000)duration=10000;
    for(;duration>16;duration-=16)tick(ms+16,1);
    if(duration>0)tick(ms+duration,1);
}
int main(void){
    int output=dup(1);
    if(output<0 || dup2(2,1)<0)return 2;
    FILE *pipeOut=fdopen(output,"wb");
    isolate();

    setup("theme-neon","theme","xlarge","en",0,0,0);
    load_settings_conf();
    load_rf_config();
    load_wallpaper_asset();
    render_screen();
    char line[1024];
    while(fgets(line,sizeof line,stdin)){
        int type,x,y,dx,dy,n;
        if(sscanf(line,"%d %d %d %d %d%n",&type,&x,&y,&dx,&dy,&n)!=5)break;
        if(type==1){
            if(x<0||x>=240||y<0||y>=320)break;
            touch(0,x,y);advance_by(dx?dx:55);touch(2,x,y);
        } else if(type==2){
            if(x<0||x>=240||y<0||y>=320||dx<0||dx>=240||dy<0||dy>=320)break;
            touch(0,x,y);
            // Mouse wheel swipes use uniform points and release without momentum.
            for(int i=1;i<=8;i++){advance_by(24);touch(1,x+(dx-x)*i/8,y+(dy-y)*i/8);}
            advance_by(90);touch(2,dx,dy);
        } else if(type==3){
            if(x < -1 || x > KEY_MAX)break;
            key(x,1,0);advance_by(y?y:80);key(x,0,0);
        } else if(type==4){
            if(x<0||x>=240||y<0||y>=320||dx<1||dx>24)break;
            int sum=0,path[24][3],consumed;
            for(int i=0;i<dx;i++){
                if(sscanf(line+n," %d %d %d%n",&path[i][0],&path[i][1],&path[i][2],&consumed)!=3)return 3;
                n+=consumed;
                int *pt=path[i];
                if(pt[0]<0||pt[0]>=240||pt[1]<0||pt[1]>=320||pt[2]<0||pt[2]>10000)return 3;
                sum+=pt[2]; if(sum>10000)return 3;
            }
            touch(0,x,y);
            for(int j=0;j<dx;j++){
                int *pt=path[j];
                advance_by(pt[2]);touch(1,pt[0],pt[1]);x=pt[0];y=pt[1];
            }
            touch(2,x,y);
        } else if(type==0)advance_by(x);
        else break;
        for(int i=0;i<150;i++){
            tick(ms+20,1);
            if(i>2&&!g_is_switching_activity&&!transition_active()&&!ui_scroll_active()&&!g_screen_dirty)break;
        }
        const char *state=inspect();
        fprintf(pipeOut,"%.*s,\"settings\":%d,\"category\":%d,\"item\":%d,\"command\":%d,\"num\":%d,\"fav\":%d,\"devices\":%d,\"activityCount\":%d,\"rows\":%d,\"rfDropped\":%u,\"help\":%d,\"sleep\":%d,\"physical\":%d,\"allPages\":%d,\"notice\":%d,\"cfg\":%d,\"theme\":\"%s\"}\n",
            (int)strlen(state)-1,state,g_settings_subview,g_selected_category,g_selected_sub_item,g_selected_device_cmd,g_numpad_sel,g_fav_sel,g_rf_device_count,g_activity_count,
            g_current_view==VIEW_DEVICE_BROWSER?browser_item_count():g_current_view==VIEW_DEVICES?get_active_dev_cmd_count():g_current_view==VIEW_SETTINGS?get_settings_sub_count():0,
            discarded,ui_help_active(),ui_sleep_active(),g_physical_nav_enabled,0,!!g_notice_until_ms,0,g_theme.name);
        fwrite(panel,1,153600,pipeOut);fflush(pipeOut);
    }
    return 0;
}
void ui_ir_learn_open(void) {}
void ui_ir_learn_close(void) {}
void ui_ir_learn_info(ir_learn_info_t *info) { memset(info, 0, sizeof(*info)); }
int ui_ir_learn_button_count(void) { return 1; }
void rf_np_fold_text(char *dst, size_t size, const char *src) {
    if (dst && size) snprintf(dst, size, "%s", src ? src : "");
}
void ui_apps_close(void) {}
void ui_apps_handle_tap(int x, int y) {}
void remote_plugin_app_leave(void) {}
int remote_plugin_app_launch(const char *id, int entry, const char *args, bool from_hub) { return -1; }

int rf_send_media_control(uint8_t control, uint8_t act_flags, int32_t value) { return 0; }
