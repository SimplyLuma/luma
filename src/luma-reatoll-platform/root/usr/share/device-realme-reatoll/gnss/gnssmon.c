#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
#include <time.h>
#include <sys/socket.h>
#include <sys/time.h>
typedef struct { unsigned short f; unsigned int n, p; } sq;
static int s; static sq d; static unsigned t;
static void qtx(unsigned id, unsigned char* tv, int tl){
  unsigned char b[160]; b[0]=0; memcpy(b+1,&t,2); memcpy(b+3,&id,2); memcpy(b+5,&tl,2);
  if(tl) memcpy(b+7,tv,tl);
  sendto(s,b,7+tl,0,(struct sockaddr*)&d,sizeof d); t++;
}
static void nmea_out(unsigned char* buf,int r){
  unsigned char* p=buf+7; unsigned char* e=buf+r;
  while(p+3<=e){
    unsigned ty=p[0]; unsigned l=0; memcpy(&l,p+1,2);
    if(ty==1){ if(p+3+l<=e){ fwrite(p+3,1,l,stdout); fflush(stdout); } }
    if(l==0) break; p+=3+l;
  }
}
static int tlv_get(unsigned char* buf,int r,unsigned ty,unsigned* vl,unsigned char** vv){
  unsigned char* p=buf+7; unsigned char* e=buf+r;
  while(p+3<=e){ unsigned x=p[0]; unsigned l=0; memcpy(&l,p+1,2);
    if(x==ty){ *vl=l; *vv=p+3; return 1; }
    if(l==0) return 0; p+=3+l; }
  return 0;
}
static unsigned long long nowms(void){ struct timeval tv; gettimeofday(&tv,0); return (unsigned long long)tv.tv_sec*1000ULL+tv.tv_usec/1000ULL; }
static int put(unsigned char* b,int o,unsigned ty,void* v,int vl){
  unsigned short l=vl; b[o]=ty; memcpy(b+o+1,&l,2); if(vl) memcpy(b+o+3,v,vl); return o+3+vl;
}
int main(int c, char** v){
  unsigned port=c>1?atoi(v[1]):70;
  unsigned char buf[2048];
  int cyc;
  for(cyc=0;;cyc++){
    s=socket(42,SOCK_DGRAM,0);
    struct timeval tvo={1,0}; setsockopt(s,SOL_SOCKET,SO_RCVTIMEO,&tvo,sizeof tvo);
    d.f=42; d.n=0; d.p=port; t=1;
    unsigned long long mask=0xF7ULL;
    unsigned char reg[11]; reg[0]=1; { unsigned short l=8; memcpy(reg+1,&l,2); } memcpy(reg+3,&mask,8);
    unsigned char nm[7]={1,4,0,0x1f,0,0,0};
    unsigned char st[25]={1,1,0,1, 0x10,4,0,1,0,0,0, 0x12,4,0,1,0,0,0, 0x13,4,0,0xe8,3,0,0};
    st[3]=1+(time(0)/60+cyc)%200;
    qtx(0x21,reg,11); usleep(400000);
    qtx(0x3e,nm,7); usleep(400000);
    qtx(0x22,st,25);
    time_t t0=time(0); time_t lastn=t0;
    sq from; unsigned fl=sizeof from;
    int got=0; int slow=0;
    unsigned vl; unsigned char* vv;
    fprintf(stderr,"cycle %d sid %d\n",cyc,st[3]);
    for(;;){
      int r=recvfrom(s,buf,sizeof buf,0,(struct sockaddr*)&from,&fl);
      if(r>0 && buf[0]==4){
        unsigned mid=0; memcpy(&mid,buf+3,2);
        if(mid==0x26){
          if(!got){
            fprintf(stderr,"first nmea at +%lds r=%d\n",(long)(time(0)-t0),r);
            int i; for(i=0;i<48&&i<r;i++) fprintf(stderr,"%02x ",buf[i]);
            fprintf(stderr,"\n");
          }
          nmea_out(buf,r); lastn=time(0); got=1; }
        else if(mid==0x28){
          unsigned long long ms=nowms(); unsigned int unc=1000; unsigned int src=0;
          unsigned char it[40]; int o=0;
          o=put(it,o,1,&ms,8); o=put(it,o,2,&unc,4); o=put(it,o,0x10,&src,4);
          qtx(0x38,it,o);
          fprintf(stderr,"inj-time-req: utc injected\n");
        }
        else if(mid==0x2a){
          double lat=0,lon=0; unsigned long long ts=0;
          if(tlv_get(buf,r,1,&vl,&vv)&&vl>=8) memcpy(&lat,vv,8);
          if(tlv_get(buf,r,2,&vl,&vv)&&vl>=8) memcpy(&lon,vv,8);
          if(tlv_get(buf,r,4,&vl,&vv)&&vl>=8) memcpy(&ts,vv,8);
          if(lat==0.0&&lon==0.0&&ts==0){
            double la=43.18,lo=12.28; float un=1000.0f; unsigned char cf=68; unsigned int psrc=6; unsigned long long ms=nowms();
            unsigned char ip[64]; int o=0;
            o=put(ip,o,0x10,&la,8); o=put(ip,o,0x11,&lo,8); o=put(ip,o,0x12,&un,4); o=put(ip,o,0x13,&cf,1); o=put(ip,o,0x1b,&ms,8); o=put(ip,o,0x1d,&psrc,4);
            qtx(0x39,ip,o);
            fprintf(stderr,"inj-pos-req: coarse pos injected\n");
          } else fprintf(stderr,"inj-pos-req: modem has pos, skip\n");
        }
        else if(mid==0x29){ fprintf(stderr,"inj-orbits-req: xtra unavailable\n"); }
        else if(mid==0x2b){ int es=-1; if(tlv_get(buf,r,1,&vl,&vv)&&vl>=4) memcpy(&es,vv,4); fprintf(stderr,"engine state %d\n",es); }
        else if(mid==0x24){ int ps=-1; if(tlv_get(buf,r,1,&vl,&vv)&&vl>=1) ps=vv[0]; fprintf(stderr,"pos report status %d\n",ps); if(ps==7){ fprintf(stderr,"engine locked, recycling\n"); break; } }
        else if(mid==0x25){ }
        else { fprintf(stderr,"ind 0x%04x\n",mid); }
      }
      time_t now=time(0);
      if(!got && now-t0>120){ slow=1; break; }
      if(got && now-lastn>300){ fprintf(stderr,"nmea silence, restarting\n"); break; }
    }
    unsigned char sp[4]={1,1,0,1}; sp[3]=st[3];
    qtx(0x23,sp,4); usleep(300000);
    close(s);
    sleep(slow?60:30);
  }
}
