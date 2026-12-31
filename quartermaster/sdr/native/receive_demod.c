/* Receive-only signed-IQ to PCM. No radio, socket or transmit API.
 * Copyright (c) 2026 Valleytech Custom Solutions. GPL-3.0-only.
 * Input: signed8 I/Q, 8MS/s, carrier at -250kHz. Output: s16le mono.
 * Fixed-size moving averages, Butterworth filters and fractional FIR.
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define PI 3.14159265358979323846
#define TAPS 257
typedef struct { double b0,b1,b2,a1,a2,z1,z2; } Biquad;
typedef struct {
    int mode,rate,phases,phase,dec,audio_dec,pos,audio_pos,clock;
    double mix_i[32],mix_q[32],avg_i[4][16],avg_q[4][16],sum_i[4],sum_q[4];
    Biquad channel_i[4],channel_q[4],audio[3];
    double prev_i,prev_q,deemph,alpha,history[TAPS],fir[8][TAPS];
    unsigned char output[4096]; size_t used; uint64_t produced;
    int failed,testing;
} Demod;
static void lowpass(Biquad *b,double rate,double cutoff,double q) {
    double w=2*PI*cutoff/rate,c=cos(w),a=sin(w)/(2*q),den=1+a;
    b->b0=(1-c)/(2*den); b->b1=(1-c)/den; b->b2=b->b0;
    b->a1=-2*c/den; b->a2=(1-a)/den; b->z1=b->z2=0;
}
static double filter(Biquad *b,double x) {
    double y=b->b0*x+b->z1;
    b->z1=b->b1*x-b->a1*y+b->z2; b->z2=b->b2*x-b->a2*y; return y;
}
static void initialize(Demod *d,int mode,int deemphasis) {
    memset(d,0,sizeof(*d)); d->mode=mode;
    d->rate=mode==0?12000:mode==1?16000:32000; d->phases=d->rate/4000;
    d->alpha=1-exp(-1/(100000.0*deemphasis*1e-6));
    for(int n=0;n<32;n++) { d->mix_i[n]=cos(2*PI*n/32); d->mix_q[n]=sin(2*PI*n/32); }
    double cutoff=mode==0?7500:mode==1?11000:100000;
    for(int n=0;n<4;n++) {
        double q=1/(2*cos(PI*(2*n+1)/16));
        lowpass(&d->channel_i[n],500000,cutoff,q); lowpass(&d->channel_q[n],500000,cutoff,q);
    }
    for(int n=0;n<3;n++) lowpass(&d->audio[n],500000,35000,1/(2*cos(PI*(2*n+1)/12)));
    double fc=(mode==0?4000:mode==1?5500:13500)/100000.0;
    for(int p=0;p<d->phases;p++) {
        double sum=0,frac=(double)p/d->phases;
        for(int n=0;n<TAPS;n++) {
            double x=n-(TAPS-1)/2.0-frac;
            double sinc=fabs(x)<1e-10?2*fc:sin(2*PI*fc*x)/(PI*x);
            double window=0.42-0.5*cos(2*PI*n/(TAPS-1))+0.08*cos(4*PI*n/(TAPS-1));
            d->fir[p][n]=sinc*window; sum+=d->fir[p][n];
        }
        for(int n=0;n<TAPS;n++) d->fir[p][n]/=sum;
    }
}
static void flush(Demod *d) {
    if(d->used && !d->testing && fwrite(d->output,1,d->used,stdout)!=d->used) d->failed=1;
    d->used=0;
}
static void output(Demod *d,double value) {
    if(!isfinite(value)) { d->failed=1; return; }
    if(value>32767) value=32767;
    if(value< -32768) value= -32768;
    int16_t s=(int16_t)lrint(value);
    d->output[d->used++]=(unsigned char)((uint16_t)s&255);
    d->output[d->used++]=(unsigned char)(((uint16_t)s>>8)&255);
    d->produced++;
    if(d->used==sizeof(d->output)) flush(d);
}
static void sample(Demod *d,double i,double q) {
    double c=d->mix_i[d->phase],s=d->mix_q[d->phase],v=i*c-q*s;
    q=i*s+q*c; i=v; d->phase=(d->phase+1)%32;
    for(int stage=0;stage<4;stage++) {
        d->sum_i[stage]+=i-d->avg_i[stage][d->pos]; d->sum_q[stage]+=q-d->avg_q[stage][d->pos];
        d->avg_i[stage][d->pos]=i; d->avg_q[stage][d->pos]=q;
        i=d->sum_i[stage]/16; q=d->sum_q[stage]/16;
    }
    d->pos=(d->pos+1)%16;
    if(++d->dec<16) return;
    d->dec=0;
    for(int n=0;n<4;n++) { i=filter(&d->channel_i[n],i); q=filter(&d->channel_q[n],q); }
    double audio;
    if(d->mode==0) audio=hypot(i,q)*16000;
    else {
        double phase=atan2(q*d->prev_i-i*d->prev_q,i*d->prev_i+q*d->prev_q);
        audio=phase*500000/(2*PI)*(d->mode==1?10240.0/5000:14456.0/75000);
        d->prev_i=i; d->prev_q=q;
    }
    for(int n=0;n<3;n++) audio=filter(&d->audio[n],audio);
    if(++d->audio_dec<5) return;
    d->audio_dec=0;
    if(d->mode==2) { d->deemph+=d->alpha*(audio-d->deemph); audio=d->deemph; }
    d->history[d->audio_pos]=audio; d->clock+=d->rate;
    if(d->clock>=100000) {
        d->clock-=100000;
        int p=d->clock/4000,at=d->audio_pos; double result=0;
        for(int n=0;n<TAPS;n++) { result+=d->history[at]*d->fir[p][n]; if(--at<0) at=TAPS-1; }
        output(d,result);
    }
    if(++d->audio_pos==TAPS) d->audio_pos=0;
}
int main(int argc,char **argv) {
    if(argc==2 && !strcmp(argv[1],"--protocol")) { puts("quartermaster-receive-demod 1 s8iq-8000000-offset250000 s16le am12000 nfm16000 wfm32000"); return 0; }
    if(argc==2 && !strcmp(argv[1],"--self-test")) {
        Demod d; initialize(&d,0,75); d.testing=1;
        for(int n=0;n<800000;n++) sample(&d,0.5*cos(-2*PI*n/32),0.5*sin(-2*PI*n/32));
        if(d.failed || d.produced!=1200) return 2;
        puts("SELF-TEST PASS"); return 0;
    }
    if(argc!=5 || strcmp(argv[1],"--mode") || strcmp(argv[3],"--deemphasis") ||
       (strcmp(argv[4],"50") && strcmp(argv[4],"75"))) { fputs("Use --mode am|nfm|wfm --deemphasis 50|75\n",stderr); return 2; }
    int mode=!strcmp(argv[2],"am")?0:!strcmp(argv[2],"nfm")?1:!strcmp(argv[2],"wfm")?2:-1;
    if(mode<0) return 2;
    Demod d; initialize(&d,mode,atoi(argv[4]));
    unsigned char block[65536]; int pending=-1;
    for(;;) {
        size_t got=fread(block,1,sizeof(block),stdin),at=0;
        if(!got) break;
        if(pending>=0) { sample(&d,(int8_t)pending/128.0,(int8_t)block[at++]/128.0); pending=-1; }
        while(at+1<got && !d.failed) { sample(&d,(int8_t)block[at]/128.0,(int8_t)block[at+1]/128.0); at+=2; }
        if(d.failed) break;
        if(at<got) pending=block[at];
    }
    flush(&d);
    if(ferror(stdin) || fflush(stdout) || d.failed || pending>=0) { fputs("Incomplete or failed IQ/PCM stream\n",stderr); return 1; }
    return 0;
}
