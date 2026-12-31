// SPDX-License-Identifier: GPL-2.0-or-later
// ctl ID W H SCALE120 SECS [dmabuf] [refuse] [type] [close] [scroll] [paced: asks for a frame only after it got one] [choose Y: opens the menu in the middle and clicks Y pixels down in it] [ppm FILE]: takes a window, plays the viewer, prints what comes, gives it back
#define _GNU_SOURCE
#include <wayland-client.h>
#include "borrow.h"
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
static struct luma_borrow_manager_v1*M;static struct luma_borrow_output_v1*O;static struct luma_borrow_seat_v1*S;static struct luma_borrow_window_v1*top;
static struct luma_borrow_window_v1*pop;static int scroll,paced,owed=1,choose,windows,dmabuf,type,refuse,closing,frames,copies,dmabufs,attaches,closed,failed;static double first;static const char*ppm;
/* Another process imports the application's buffer, as luma-borrowd's encoder would. */
typedef struct{int fd[4],n,w,h;uint32_t f,st[4],off[4];uint64_t mod;}Planes;static EGLDisplay E;static int imports,import_failed;
static void egl_start(void){E=eglGetPlatformDisplay(EGL_PLATFORM_SURFACELESS_MESA,0,0);eglInitialize(E,0,0);eglBindAPI(EGL_OPENGL_ES_API);const EGLint c[]={EGL_CONTEXT_CLIENT_VERSION,2,EGL_NONE};eglMakeCurrent(E,EGL_NO_SURFACE,EGL_NO_SURFACE,eglCreateContext(E,EGL_NO_CONFIG_KHR,EGL_NO_CONTEXT,c));printf("importer: %s\n",glGetString(GL_RENDERER));}
static void write_ppm(const char*n,const uint8_t*p,int w,int h,int st,int bgr){FILE*f=fopen(n,"w");fprintf(f,"P6 %d %d 255\n",w,h);for(int y=0;y<h;y++)for(int x=0;x<w;x++){const uint8_t*q=p+y*st+x*4;fputc(q[bgr?2:0],f);fputc(q[1],f);fputc(q[bgr?0:2],f);}fclose(f);}
static void import(Planes*p){static const EGLint A[4][5]={{EGL_DMA_BUF_PLANE0_FD_EXT,EGL_DMA_BUF_PLANE0_OFFSET_EXT,EGL_DMA_BUF_PLANE0_PITCH_EXT,EGL_DMA_BUF_PLANE0_MODIFIER_LO_EXT,EGL_DMA_BUF_PLANE0_MODIFIER_HI_EXT},{EGL_DMA_BUF_PLANE1_FD_EXT,EGL_DMA_BUF_PLANE1_OFFSET_EXT,EGL_DMA_BUF_PLANE1_PITCH_EXT,EGL_DMA_BUF_PLANE1_MODIFIER_LO_EXT,EGL_DMA_BUF_PLANE1_MODIFIER_HI_EXT},{EGL_DMA_BUF_PLANE2_FD_EXT,EGL_DMA_BUF_PLANE2_OFFSET_EXT,EGL_DMA_BUF_PLANE2_PITCH_EXT,EGL_DMA_BUF_PLANE2_MODIFIER_LO_EXT,EGL_DMA_BUF_PLANE2_MODIFIER_HI_EXT},{EGL_DMA_BUF_PLANE3_FD_EXT,EGL_DMA_BUF_PLANE3_OFFSET_EXT,EGL_DMA_BUF_PLANE3_PITCH_EXT,EGL_DMA_BUF_PLANE3_MODIFIER_LO_EXT,EGL_DMA_BUF_PLANE3_MODIFIER_HI_EXT}};
 EGLint a[64];int k=0;
#define P(x) a[k++]=(EGLint)(x)
 P(EGL_WIDTH);P(p->w);P(EGL_HEIGHT);P(p->h);P(EGL_LINUX_DRM_FOURCC_EXT);P(p->f);for(int i=0;i<p->n;i++){P(A[i][0]);P(p->fd[i]);P(A[i][1]);P(p->off[i]);P(A[i][2]);P(p->st[i]);if(p->mod!=0x00ffffffffffffffULL){P(A[i][3]);P(p->mod);P(A[i][4]);P(p->mod>>32);}}P(EGL_NONE);
 PFNEGLCREATEIMAGEKHRPROC ci=(void*)eglGetProcAddress("eglCreateImageKHR");PFNEGLDESTROYIMAGEKHRPROC di=(void*)eglGetProcAddress("eglDestroyImageKHR");PFNGLEGLIMAGETARGETTEXTURE2DOESPROC tx=(void*)eglGetProcAddress("glEGLImageTargetTexture2DOES");
 EGLImageKHR im=ci(E,EGL_NO_CONTEXT,EGL_LINUX_DMA_BUF_EXT,0,a);if(!im){import_failed++;return;}GLuint t,f;glGenTextures(1,&t);glBindTexture(GL_TEXTURE_2D,t);tx(GL_TEXTURE_2D,im);glGenFramebuffers(1,&f);glBindFramebuffer(GL_FRAMEBUFFER,f);glFramebufferTexture2D(GL_FRAMEBUFFER,GL_COLOR_ATTACHMENT0,GL_TEXTURE_2D,t,0);
 if(glCheckFramebufferStatus(GL_FRAMEBUFFER)==GL_FRAMEBUFFER_COMPLETE){uint8_t*b=malloc((size_t)p->w*p->h*4);glReadPixels(0,0,p->w,p->h,GL_RGBA,GL_UNSIGNED_BYTE,b);if(ppm&&p->w>200)write_ppm(ppm,b,p->w,p->h,p->w*4,0);free(b);imports++;}else import_failed++;glDeleteFramebuffers(1,&f);glDeleteTextures(1,&t);di(E,im);}
typedef struct{Planes pl[32];struct luma_borrow_surface_v1*s;uint32_t id[32];void*p[32];int w[32],h[32],st[32],n;uint32_t held;int isdma[32];}Surf;static Surf*biggest;
static double now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec/1e9;}
static void s_shm(void*d,struct luma_borrow_surface_v1*s,uint32_t id,int fd,int w,int h,int st,uint32_t f){Surf*u=d;int i=u->n++%32;u->id[i]=id;u->w[i]=w;u->h[i]=h;u->st[i]=st;u->isdma[i]=0;u->p[i]=mmap(0,(size_t)st*h,PROT_READ,MAP_SHARED,fd,0);close(fd);copies++;printf("shm %u %dx%d\n",id,w,h);}
static void s_dma(void*d,struct luma_borrow_surface_v1*s,uint32_t id,int fd,uint32_t pl,uint32_t pn,int w,int h,uint32_t st,uint32_t off,uint32_t f,uint32_t mh,uint32_t ml){Surf*u=d;static int i;if(!pl){i=u->n++%32;u->id[i]=id;u->w[i]=w;u->h[i]=h;u->isdma[i]=1;u->p[i]=0;u->pl[i]=(Planes){.w=w,.h=h,.f=f,.mod=(uint64_t)mh<<32|ml};dmabufs++;}Planes*p=&u->pl[i];p->fd[p->n]=fd;p->st[p->n]=st;p->off[p->n++]=off;printf("dmabuf %u plane %u/%u %dx%d %.4s modifier %08x%08x stride %u\n",id,pl,pn,w,h,(char*)&f,mh,ml,st);}
static void s_place(void*d,struct luma_borrow_surface_v1*s,int x,int y,uint32_t o,int w,int h){static int n;if(n++<3)printf("place %d,%d %dx%d\n",x,y,w,h);}
static void s_damage(void*d,struct luma_borrow_surface_v1*s,int x,int y,int w,int h){}
static void s_attach(void*d,struct luma_borrow_surface_v1*s,uint32_t id){Surf*u=d;attaches++;if(!first)first=now();for(int i=0;i<32;i++)if(u->id[i]==id){if(ppm&&u->p[i]&&u->w[i]>200)write_ppm(ppm,u->p[i],u->w[i],u->h[i],u->st[i],1);
 if(u->isdma[i]){if(refuse){luma_borrow_surface_v1_refuse_buffer(s,id);return;}import(&u->pl[i]);if(u->held)luma_borrow_surface_v1_release_buffer(s,u->held);u->held=id;return;}}luma_borrow_surface_v1_release_buffer(s,id);}
static void s_fd(void*d,struct luma_borrow_surface_v1*s,int fd){close(fd);}static void s_u(void*d,struct luma_borrow_surface_v1*s,uint32_t n){}static void s_gone(void*d,struct luma_borrow_surface_v1*s){}
static void s_src(void*d,struct luma_borrow_surface_v1*s,int x,int y,int w,int h){printf("source %d,%d %dx%d\n",x,y,w,h);}static void s_yuv(void*d,struct luma_borrow_surface_v1*s,uint32_t c,uint32_t r){printf("yuv %u %u\n",c,r);}
static void s_bgone(void*d,struct luma_borrow_surface_v1*s,uint32_t id){Surf*u=d;for(int i=0;i<32;i++)if(u->id[i]==id){for(int k=0;k<u->pl[i].n;k++)close(u->pl[i].fd[k]);u->pl[i].n=0;if(u->p[i])munmap(u->p[i],(size_t)u->st[i]*u->h[i]);u->id[i]=0;u->p[i]=0;}}
static const struct luma_borrow_surface_v1_listener sl={s_place,s_shm,s_dma,s_damage,s_attach,s_fd,s_u,s_gone,s_src,s_yuv,s_bgone};
static void w_s(void*d,struct luma_borrow_window_v1*w,const char*t){printf("text \"%s\"\n",t);}static void w_lim(void*d,struct luma_borrow_window_v1*w,int a,int b,int c,int e){printf("limits %d %d %d %d\n",a,b,c,e);}
static void w_ask(void*d,struct luma_borrow_window_v1*w,uint32_t a,uint32_t v){printf("ask %u %u\n",a,v);}
static void w_surf(void*d,struct luma_borrow_window_v1*w,struct luma_borrow_surface_v1*s){Surf*u=calloc(1,sizeof*u);u->s=s;luma_borrow_surface_v1_add_listener(s,&sl,u);}
static void w_done(void*d,struct luma_borrow_window_v1*w,uint32_t f,int x,int y,int W,int H,int gx,int gy){static int lw,lh;frames++;owed=1;if(W!=lw||H!=lh)printf("done %u at %d,%d size %dx%d geometry %d,%d\n",f,x,y,W,H,gx,gy);lw=W;lh=H;}
static void w_closed(void*d,struct luma_borrow_window_v1*w){printf("closed\n");if(w==top)closed=1;}static void w_idle(void*d,struct luma_borrow_window_v1*w,uint32_t a){printf("idle_inhibit %u\n",a);}
static void w_asking(void*d,struct luma_borrow_window_v1*w,uint32_t a){printf("asking %u\n",a);}
static const struct luma_borrow_window_v1_listener wl={w_s,w_s,w_lim,w_ask,w_surf,w_done,w_closed,w_idle,w_asking};
static void o_win(void*d,struct luma_borrow_output_v1*o,struct luma_borrow_window_v1*w,uint32_t h,uint32_t l,uint32_t k,struct luma_borrow_window_v1*p){printf("window %llu kind %u\n",(unsigned long long)h<<32|l,k);if(!top){top=w;puts("borrowed");}if(k==2)pop=w;luma_borrow_window_v1_add_listener(w,&wl,0);}
static void o_fail(void*d,struct luma_borrow_output_v1*o,uint32_t h,uint32_t l,uint32_t r){printf("failed %u\n",r);failed=1;}
static const struct luma_borrow_output_v1_listener ol={o_win,o_fail};
static void q_c(void*d,struct luma_borrow_seat_v1*s,uint32_t c){printf("cursor %u\n",c);}static void q_d(void*d,struct luma_borrow_seat_v1*s,uint32_t c){}
static void q_p(void*d,struct luma_borrow_seat_v1*s,int fd,int w,int h,int x,int y,uint32_t sc){printf("cursor picture %dx%d scale %u\n",w,h,sc);close(fd);}
static void q_t(void*d,struct luma_borrow_seat_v1*s,uint32_t a,uint32_t h,uint32_t p){printf("text_input %u hint %u purpose %u\n",a,h,p);}
static void q_tp(void*d,struct luma_borrow_seat_v1*s,struct luma_borrow_window_v1*w,int x,int y,int W,int H){printf("text_place %d,%d %dx%d\n",x,y,W,H);}
static void q_ts(void*d,struct luma_borrow_seat_v1*s,const char*t,uint32_t c,uint32_t a){printf("text_surrounding %zu bytes cursor %u\n",strlen(t),c);}
static const struct luma_borrow_seat_v1_listener ql={q_c,q_d,q_p,q_t,q_tp,q_ts};
static void g(void*d,struct wl_registry*r,uint32_t n,const char*i,uint32_t v){if(!strcmp(i,"luma_borrow_manager_v1"))M=wl_registry_bind(r,n,&luma_borrow_manager_v1_interface,1);}static void gr(void*d,struct wl_registry*r,uint32_t n){}
static const struct wl_registry_listener rl={g,gr};
int main(int a,char**v){setvbuf(stdout,0,_IOLBF,0);unsigned long long id=strtoull(v[1],0,10);int W=atoi(v[2]),H=atoi(v[3]),sc=atoi(v[4]);double secs=atof(v[5]);for(int i=6;i<a;i++){if(!strcmp(v[i],"dmabuf"))dmabuf=1;if(!strcmp(v[i],"type"))type=1;if(!strcmp(v[i],"refuse"))refuse=1;if(!strcmp(v[i],"close"))closing=1;if(!strcmp(v[i],"scroll"))scroll=1;if(!strcmp(v[i],"paced"))paced=1;if(!strcmp(v[i],"choose"))choose=atoi(v[++i]);if(!strcmp(v[i],"ppm"))ppm=v[++i];}
 struct wl_display*D=wl_display_connect(0);if(!D){puts("no display");return 2;}wl_registry_add_listener(wl_display_get_registry(D),&rl,0);wl_display_roundtrip(D);if(!M){puts("interface not offered");return 3;}
 O=luma_borrow_manager_v1_create_output(M,sc,60000);luma_borrow_output_v1_add_listener(O,&ol,0);S=luma_borrow_output_v1_get_seat(O);luma_borrow_seat_v1_add_listener(S,&ql,0);if(dmabuf)egl_start();if(dmabuf)luma_borrow_output_v1_accept_buffers(O,1);
 luma_borrow_output_v1_attach_window(O,id>>32,(uint32_t)id,W,H);double t0=now(),tick=t0;int step=0,typed=0;
 while(now()-t0<secs&&!closed&&!failed){double t=now();if(t-tick>1/60.){tick=t;if(!paced||owed){owed=0;luma_borrow_output_v1_frame_done(O);}step++;if(choose&&top&&(step==60||step==62)){luma_borrow_seat_v1_keyboard_focus(S,top);luma_borrow_seat_v1_pointer_motion(S,top,wl_fixed_from_int(W/2),wl_fixed_from_int(H/2+22));luma_borrow_seat_v1_pointer_button(S,0x110,step==60);}if(choose&&pop&&(step==130||step==132)){luma_borrow_seat_v1_pointer_motion(S,pop,wl_fixed_from_int(50),wl_fixed_from_int(choose));luma_borrow_seat_v1_pointer_button(S,0x110,step==130);}if(scroll&&top&&step==60){luma_borrow_seat_v1_keyboard_focus(S,top);luma_borrow_seat_v1_pointer_motion(S,top,wl_fixed_from_int(W/2),wl_fixed_from_int(H/2));printf("before scrolling: %d attaches\n",attaches);}if(scroll&&top&&step>60&&step%6==0)luma_borrow_seat_v1_pointer_axis(S,0,0,wl_fixed_from_int(15),0,120,0);if(closing&&top&&step==60)luma_borrow_window_v1_close(top);
   if(type&&top&&step==60){luma_borrow_seat_v1_keyboard_focus(S,top);luma_borrow_seat_v1_pointer_motion(S,top,wl_fixed_from_int(W/2),wl_fixed_from_int(H/2));luma_borrow_seat_v1_pointer_button(S,0x110,1);luma_borrow_seat_v1_pointer_button(S,0x110,0);}
   if(type&&top&&step==100)luma_borrow_seat_v1_text_preedit(S,"にほ",6,6);if(type&&top&&step==130)luma_borrow_seat_v1_text_commit(S,"日本 ");
   if(type&&top&&step>140&&step%12==0&&typed<20){luma_borrow_seat_v1_key(S,30+typed%9,1);luma_borrow_seat_v1_key(S,30+typed%9,0);typed++;}}
  wl_display_flush(D);struct pollfd p={wl_display_get_fd(D),POLLIN};while(wl_display_prepare_read(D))wl_display_dispatch_pending(D);if(poll(&p,1,4)>0)wl_display_read_events(D);else wl_display_cancel_read(D);if(wl_display_dispatch_pending(D)<0)break;}
 printf("total: %d states, %d attaches, %d shm buffers, %d dma-bufs, first picture after %.0f ms, display error %d, %d imported, %d imports failed\n",frames,attaches,copies,dmabufs,(first-t0)*1e3,wl_display_get_error(D),imports,import_failed);
 if(top)luma_borrow_window_v1_give_back(top);wl_display_roundtrip(D);wl_display_disconnect(D);return failed;}
