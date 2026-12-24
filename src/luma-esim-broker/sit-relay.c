/* SPDX-License-Identifier: Apache-2.0
 * luma-esim-sit-relay: the "lpac" that sit-lpa launches on SIT modems.
 * fd 3 carries the owned-FD wire (luma-owned-apdu-wire.h) from the broker's
 * lpac; stdout/stdin carry lpac's stdio APDU JSON to and from sit-lpa, which
 * owns the SIT channel and closes it on exit. APDU bytes are never logged.
 */
#include "luma-owned-apdu-wire.h"
#include <json-glib/json-glib.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define FRAME (LUMA_APDU_HEADER+LUMA_APDU_MAX)

static void wipe(void *p,size_t n){volatile guint8 *b=p;while(n--)*b++=0;}

static const char *func_name(guint32 op){
  switch(op){
  case LUMA_CONNECT:return "connect";
  case LUMA_OPEN:return "logic_channel_open";
  case LUMA_TRANSMIT:return "transmit";
  case LUMA_CLOSE:return "logic_channel_close";
  case LUMA_DISCONNECT:return "disconnect";
  default:return NULL;
  }
}

/* One stdio JSON round trip. Returns FALSE on a broken peer. */
static gboolean ask(const char *func,const guint8 *data,guint32 len,gint64 *ecode,GBytes **reply){
  static const char hex[]="0123456789abcdef";
  g_autofree char *param=NULL;char *line=NULL;size_t cap=0;gboolean ok=FALSE;
  JsonParser *parser=NULL;
  *ecode=-1;*reply=NULL;
  if(len){
    param=g_malloc(len*2+1);
    for(guint32 i=0;i<len;i++){param[i*2]=hex[data[i]>>4];param[i*2+1]=hex[data[i]&15];}
    param[len*2]=0;
  }
  if(printf("{\"type\":\"apdu\",\"payload\":{\"func\":\"%s\",\"param\":%s%s%s}}\n",func,
            param?"\"":"",param?param:"null",param?"\"":"")<0||fflush(stdout))goto out;
  ssize_t n=getline(&line,&cap,stdin);
  if(n<=0||n>(ssize_t)(FRAME*2+256))goto out;
  parser=json_parser_new();
  if(!json_parser_load_from_data(parser,line,n,NULL))goto out;
  JsonNode *root=json_parser_get_root(parser);
  if(!root||!JSON_NODE_HOLDS_OBJECT(root))goto out;
  JsonObject *o=json_node_get_object(root);
  if(g_strcmp0(json_object_get_string_member_with_default(o,"type",""),"apdu"))goto out;
  JsonObject *p=json_object_get_object_member(o,"payload");
  if(!p||!json_object_has_member(p,"ecode"))goto out;
  *ecode=json_object_get_int_member(p,"ecode");
  const char *rx=json_object_get_string_member_with_default(p,"data",NULL);
  if(rx){
    size_t m=strlen(rx);
    if(m%2||m/2>LUMA_APDU_MAX)goto out;
    guint8 *bytes=g_malloc(m/2+1);
    for(size_t i=0;i<m/2;i++){
      int hi=g_ascii_xdigit_value(rx[i*2]),lo=g_ascii_xdigit_value(rx[i*2+1]);
      if(hi<0||lo<0){wipe(bytes,m/2);g_free(bytes);goto out;}
      bytes[i]=(guint8)(hi<<4|lo);
    }
    *reply=g_bytes_new_take(bytes,m/2);
  }
  ok=TRUE;
out:
  if(param)wipe(param,len*2);
  if(line){wipe(line,cap);free(line);}
  g_clear_object(&parser);
  return ok;
}

int main(void){
  guint8 *in=g_malloc(FRAME),out[LUMA_APDU_HEADER+LUMA_APDU_MAX];
  int status=1;
  /* stdout is the JSON channel; nothing else may write to it. */
  setvbuf(stdout,NULL,_IOFBF,1<<16);
  for(;;){
    ssize_t n=recv(3,in,FRAME,0);
    if(n<0&&errno==EINTR)continue;
    if(n==0){status=0;break;}  /* lpac exited; sit-lpa closes the channel */
    if(n<(ssize_t)LUMA_APDU_HEADER||luma_wire_get(in)!=LUMA_APDU_MAGIC||
       luma_wire_get(in+12)!=(guint32)n-LUMA_APDU_HEADER)break;
    guint32 sequence=luma_wire_get(in+4),op=luma_wire_get(in+8),len=(guint32)n-LUMA_APDU_HEADER;
    const char *func=func_name(op);
    if(!func)break;
    if((op==LUMA_OPEN&&(!len||len>32))||(op==LUMA_CLOSE&&len!=1)||(op==LUMA_TRANSMIT&&len<4)||
       ((op==LUMA_CONNECT||op==LUMA_DISCONNECT)&&len))break;
    gint64 ecode;GBytes *reply=NULL;
    if(!ask(func,in+LUMA_APDU_HEADER,len,&ecode,&reply))break;
    guint32 result=1,size=0;
    if(op==LUMA_OPEN&&ecode>=1&&ecode<=3){out[LUMA_APDU_HEADER]=(guint8)ecode;size=1;result=0;}
    else if(op==LUMA_TRANSMIT&&ecode==0&&reply&&g_bytes_get_size(reply)>=2){
      size=(guint32)g_bytes_get_size(reply);memcpy(out+LUMA_APDU_HEADER,g_bytes_get_data(reply,NULL),size);result=0;
    }
    else if(op!=LUMA_OPEN&&op!=LUMA_TRANSMIT&&ecode==0)result=0;
    if(reply){gsize m;gconstpointer bytes=g_bytes_get_data(reply,&m);wipe((void*)bytes,m);g_bytes_unref(reply);}
    luma_wire_put(out,LUMA_APDU_MAGIC);luma_wire_put(out+4,sequence);
    luma_wire_put(out+8,result);luma_wire_put(out+12,size);
    ssize_t w=send(3,out,LUMA_APDU_HEADER+size,MSG_NOSIGNAL);
    wipe(out,LUMA_APDU_HEADER+size);
    if(w!=(ssize_t)(LUMA_APDU_HEADER+size))break;
  }
  wipe(in,FRAME);g_free(in);
  close(3);
  return status;
}
