#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/select.h>

#define MAXCL 32

int main(int argc, char** argv){
  const char* path = argc>1 ? argv[1] : "/var/run/gps-nmea.sock";
  unlink(path);
  int ls = socket(AF_UNIX, SOCK_STREAM, 0);
  if(ls<0){perror("socket");return 1;}
  struct sockaddr_un a;
  memset(&a,0,sizeof a);
  a.sun_family=AF_UNIX;
  strncpy(a.sun_path,path,sizeof a.sun_path-1);
  if(bind(ls,(struct sockaddr*)&a,sizeof a)<0){perror("bind");return 1;}
  if(listen(ls,4)<0){perror("listen");return 1;}
  int cl[MAXCL]; int n=0; int i;
  char buf[4096];
  while(1){
    fd_set rs; FD_ZERO(&rs); FD_SET(0,&rs); FD_SET(ls,&rs);
    int max=ls;
    for(i=0;i<n;i++){FD_SET(cl[i],&rs); if(cl[i]>max)max=cl[i];}
    int r=select(max+1,&rs,0,0,0);
    if(r<0){ if(errno==EINTR) continue; perror("select"); return 1; }
    if(FD_ISSET(ls,&rs) && n<MAXCL){
      int c=accept(ls,0,0);
      if(c>=0) cl[n++]=c;
    }
    for(i=0;i<n;i++){
      if(FD_ISSET(cl[i],&rs)){
        ssize_t k=read(cl[i],buf,sizeof buf);
        if(k<=0){ close(cl[i]); cl[i]=cl[n-1]; n--; i--; }
      }
    }
    if(FD_ISSET(0,&rs)){
      ssize_t k=read(0,buf,sizeof buf);
      if(k<=0) return 0;
      for(i=0;i<n;i++){
        if(write(cl[i],buf,(size_t)k)<0){ close(cl[i]); cl[i]=cl[n-1]; n--; i--; }
      }
    }
  }
}
