#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/time.h>
typedef struct { unsigned short f; unsigned int n, p; } sq;
int main(int c, char** v){
  if(c<3){fprintf(stderr,"usage: qraw PORT MSGID [HEXTLV]\n");return 2;}
  unsigned port=atoi(v[1]); unsigned id=strtoul(v[2],0,10);
  unsigned char tv[256]; int tl=0;
  if(c>3&&v[3][0]){
    char hx[3]={0,0,0}; int i;
    for(i=0;v[3][i]&&v[3][i+1]&&tl<256;i+=2){
      hx[0]=v[3][i];hx[1]=v[3][i+1];
      tv[tl++]=(unsigned char)strtoul(hx,0,16);
    }
  }
  int s=socket(42,SOCK_DGRAM,0);
  if(s<0){perror("socket");return 1;}
  struct timeval tvo={3,0};
  setsockopt(s,SOL_SOCKET,SO_RCVTIMEO,&tvo,sizeof tvo);
  sq d; d.f=42; d.n=0; d.p=port;
  unsigned char b[512]; b[0]=0;
  unsigned short t=1; memcpy(b+1,&t,2);
  memcpy(b+3,&id,2);
  unsigned short l=tl; memcpy(b+5,&l,2);
  if(tl)memcpy(b+7,tv,tl);
  if(sendto(s,b,7+tl,0,(struct sockaddr*)&d,sizeof d)<0){perror("sendto");return 1;}
  int r=recvfrom(s,b,sizeof b,0,0,0);
  if(r<0){fprintf(stderr,"qraw: no response\n");return 1;}
  int i; for(i=0;i<r;i++) printf("%02x ",b[i]);
  printf("\n");
  return 0;
}
