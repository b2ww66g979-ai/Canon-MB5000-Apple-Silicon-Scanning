from pathlib import Path
import shutil
P=Path
def sub(s,old,new):
 assert old in s,old
 return s.replace(old,new)
p=P('server/scanner.cpp')
s=p.read_text()
s=sub(s,'writeSettingProfile(int bits, std::ostream&','writeSettingProfile(int bits, bool flatbed, std::ostream&')
s=sub(s,'p->writeSettingProfile(mMaxBits, os);','p->writeSettingProfile(mMaxBits, this == p->mpPlaten, os);')
s=sub(s,'    for (const auto& res : mDiscreteResolutions)','''    auto advertised=mDiscreteResolutions;
    if (flatbed && std::find(advertised.begin(),advertised.end(),1200)!=advertised.end())
      advertised.insert(advertised.end(), {2400,4800,9600,19200});
    for (const auto& res : advertised)''')
p.write_text(s)
p=P('server/server.cpp')
s=sub(p.read_text(),'    if (job) {\n      response.setStatus(HttpServer::HTTP_CREATED);','''    if (job && job->isAborted()) {
      response.setStatus(HttpServer::HTTP_BAD_REQUEST);
      response.setHeader(HttpServer::HTTP_HEADER_CONTENT_TYPE, "text/plain");
      response.send() << "Invalid scan area or resolution. Above 1200 dpi, use a flatbed crop up to 144 megapixels and 24000 pixels per edge.";
      return;
    }
    if (job) {
      response.setStatus(HttpServer::HTTP_CREATED);''')
p.write_text(s)
p=P('server/scanjob.cpp')
s=sub(p.read_text(),'#include "imageformats/jpegencoder.h"','#include "imageformats/jpegencoder.h"\n#include "interpolation.h"')
s=sub(s,'  bool mColorScan;','  bool mColorScan=false;\n  int outputDpi=0,outputWidth=0,outputHeight=0;')
s=sub(s,'''  if (mColorMode.empty()) {
    if (mIntent == "Photo")
      mColorMode = mpScanner->colorScanModeName();
    else
      mColorMode = mpScanner->grayScanModeName();''','''  if (mColorMode.empty()) {
    mColorScan = (mIntent == "Photo");
    mColorMode = mColorScan ? mpScanner->colorScanModeName() : mpScanner->grayScanModeName();''')
s=sub(s,'  double px_per_unit = 1.0;', '''  if (res_dpi!=75 && res_dpi!=150 && res_dpi!=300 && res_dpi!=600 && res_dpi!=1200 &&
      res_dpi!=2400 && res_dpi!=4800 && res_dpi!=9600 && res_dpi!=19200) {
    err=PWG_INVALID_SCAN_TICKET;
    res_dpi=300;
  }
  outputDpi=static_cast<int>(res_dpi);
  double px_per_unit = 1.0;''')
s=sub(s,'  mRes_dpi = res_dpi;', '''  mRes_dpi = std::min(outputDpi,1200);
  if (outputDpi>1200) {
    // eSCL regions normally use 1/300 inch. Convert to optical pixels first.
    if(units.empty()) {
      mLeft_px=left*res_dpi/300.; mTop_px=top*res_dpi/300.;
      mWidth_px=width*res_dpi/300.; mHeight_px=height*res_dpi/300.;
    }
    const int scale=outputDpi/1200;
    double w=std::round(mWidth_px),h=std::round(mHeight_px);
    if (!mb5000::cropAllowed(w,h) || !std::isfinite(mLeft_px) || !std::isfinite(mTop_px) ||
        mLeft_px<0 || mTop_px<0 || mLeft_px+w>2553*res_dpi/300. || mTop_px+h>3509*res_dpi/300. ||
        w<scale*4 || h<scale*4) err=PWG_INVALID_SCAN_TICKET;
    else { outputWidth=int(w); outputHeight=int(h); }
    mLeft_px/=scale; mTop_px/=scale; mWidth_px/=scale; mHeight_px/=scale;
  }''')
s=sub(s,'  applyDeviceOptions(options);','''  if (outputDpi>1200 && (inputSource!="Platen" || mBitDepth!=8)) err=PWG_INVALID_SCAN_TICKET;
  if (!err) applyDeviceOptions(options);''')
s=sub(s,'    for (auto p : { &left, &right, &top, &bottom })\n      *p = ::floor(*p + 0.5);','''    if (outputDpi<=1200 || opt[SANE_NAME_SCAN_TL_X].unit()==SANE_UNIT_PIXEL)
      for (auto p : { &left, &right, &top, &bottom })
        *p = ::floor(*p + 0.5);''')
s=sub(s,'  std::shared_ptr<ImageEncoder> pEncoder;', '''  std::shared_ptr<ImageEncoder> pEncoder;
  std::unique_ptr<mb5000::Bicubic> scaler;''')
s=sub(s,'pEncoder->setResolutionDpi(mRes_dpi);','pEncoder->setResolutionDpi(outputDpi);')
s=sub(s,'  while (isProcessing()) {\n    int linesWritten = 0;', '''  if (isProcessing() && outputDpi>1200) {
    const auto p=mpSession->parameters();
    if(p->depth!=8 || p->pixels_per_line<=0 || p->lines<=0 ||
       p->pixels_per_line>24000 || p->lines>24000) {
      mState=aborted; mStateReason=PWG_ERRORS_DETECTED; closeSession(); return;
    }
    scaler=std::make_unique<mb5000::Bicubic>(p->pixels_per_line,p->lines,outputWidth,outputHeight,mColorScan?3:1);
    pEncoder->setWidth(outputWidth);
    pEncoder->setHeight(outputHeight);
  }
  while (isProcessing()) {
    int linesWritten = 0;
    const int inputHeight=scaler ? mpSession->parameters()->lines : pEncoder->height();
    auto emitLine=[&](const void* data){
      if(!isProcessing() || !os) throw std::runtime_error("Scan stopped");
      pEncoder->writeLine(data);
    };
    auto writeInput=[&](const void* data){
      if(scaler) scaler->push(data,emitLine);
      else emitLine(data);
    };''')
s=sub(s,'pEncoder->writeLine(buffer.data());','writeInput(buffer.data());')
s=sub(s,'linesWritten >= pEncoder->height()', 'linesWritten >= inputHeight')
s=sub(s,'linesWritten < pEncoder->height()', 'linesWritten < inputHeight')
s=sub(s,'(pEncoder->height() - linesWritten)', '(inputHeight - linesWritten)')
p.write_text(s)
shutil.copy2('../interpolation.h','server/interpolation.h')
