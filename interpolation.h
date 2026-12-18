// SPDX-License-Identifier: GPL-3.0-or-later
// Catmull-Rom bicubic interpolation. Four rows of floating point samples
// are retained irrespective of the height of the output image.
#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>
#include <vector>
namespace mb5000 {
inline bool cropAllowed(double w, double h) {
  return w >= 1 && h >= 1 && w <= 24000 && h <= 24000 && w*h <= 144000000;
}
struct Tap {
  int i[4];
  float w[4];
  Tap(int x,int from,int to) {
    double pos=(x+0.5)*from/to-0.5;
    int base=static_cast<int>(std::floor(pos));
    float t=pos-base, t2=t*t, t3=t*t2;
    w[0]=-0.5f*t+t2-0.5f*t3;
    w[1]=1-2.5f*t2+1.5f*t3;
    w[2]=0.5f*t+2*t2-1.5f*t3;
    w[3]=-0.5f*t2+0.5f*t3;
    for(int k=0;k<4;++k) i[k]=std::clamp(base-1+k,0,from-1);
  }
};
class Bicubic {
  int sw,sh,dw,dh,channels,received=0,emitted=0;
  std::vector<Tap> horizontal;
  std::array<std::vector<float>,4> rows;
  std::vector<unsigned char> output;
public:
  Bicubic(int w,int h,int outW,int outH,int c):sw(w),sh(h),dw(outW),dh(outH),channels(c) {
    if (!cropAllowed(dw,dh)||sw<1||sh<1||sw>24000||sh>24000||(c!=1&&c!=3))
      throw std::runtime_error("Invalid interpolation geometry");
    for(int x=0;x<dw;x++) horizontal.emplace_back(x,sw,dw);
    for(auto& r:rows) r.resize(dw*c);
    output.resize(dw*c);
  }
  template<class Write> void push(const void* ptr,Write write) {
    if(received>=sh) return;
    auto src=static_cast<const unsigned char*>(ptr);
    auto& row=rows[received%4];
    for(int x=0;x<dw;x++) {
      const auto& a=horizontal[x];
      for(int c=0;c<channels;c++) {
        float sum=0;
        for(int i=0;i<4;i++) sum+=a.w[i]*src[a.i[i]*channels+c];
        row[x*channels+c]=sum;
      }
    }
    ++received;
    while(emitted<dh) {
      Tap b(emitted,sh,dh);
      if(b.i[3]>=received) break;
      const auto &r0=rows[b.i[0]%4], &r1=rows[b.i[1]%4], &r2=rows[b.i[2]%4], &r3=rows[b.i[3]%4];
      for(size_t x=0;x<output.size();++x) {
        float f=b.w[0]*r0[x]+b.w[1]*r1[x]+b.w[2]*r2[x]+b.w[3]*r3[x];
        output[x]=static_cast<unsigned char>(std::clamp(f+0.5f,0.f,255.f));
      }
      write(output.data());
      ++emitted;
    }
  }
};
}
