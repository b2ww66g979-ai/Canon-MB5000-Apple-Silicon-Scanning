import os,pathlib,subprocess,re,concurrent.futures
base=pathlib.Path(__file__).resolve().parent
os.environ.setdefault('MACOSX_DEPLOYMENT_TARGET', '11.0')

def replace_once(source, old, new):
 if source.count(old) != 1:
  raise RuntimeError(f'Expected one upstream match: {old!r}')
 return source.replace(old, new)
subprocess.run(['tar','-xf','airsane.tar.gz'],cwd=base,check=True)
os.chdir(base/'AirSane-0.4.16')
P=pathlib.Path
p=P('zeroconf/mdnspublisher-dnssd.mm')
s=p.read_text().replace('                           ifindex,','                           kDNSServiceInterfaceIndexLocalOnly,').replace('                           nullptr,\n                           htons(port),','                           "localhost.",\n                           htons(port),')
s=re.sub(r'  NSHost\* host = \[NSHost currentHost\];.*?p->mHostname = p->mHostnameFqdn.substr\(0, pos\);',
         '  p->mHostnameFqdn = "localhost.";\\n  p->mHostname = "localhost";', s, flags=re.S)
p.write_text(s)
p=P('server/server.cpp')
s=p.read_text().replace("    if (mScanners.empty()) return 1;\n","").replace("    if (mScanners.empty()) return false;\n","").replace('      chooseUniquePublishedName(pScanner.get());','      pScanner->setPublishedName("Canon MB5000 AirScan");').replace('      if (matchIgnorelist(s)) {','      if (s.name.rfind("pixma:MB5000",0) != 0 || !mScanners.empty() || matchIgnorelist(s)) {').replace('    ::clock_gettime(CLOCK_MONOTONIC, &t);\n    float t1', '    if (mScanners.empty()) return false;\n    ::clock_gettime(CLOCK_MONOTONIC, &t);\n    float t1')
p.write_text(s)
p=P('web/httpserver.cpp')
s=p.read_text()
for typ,cond in [('sockaddr_in','ntohl(addr.in.sin_addr.s_addr) == INADDR_LOOPBACK'),('sockaddr_in6','IN6_IS_ADDR_LOOPBACK(&addr.in6.sin6_addr)')]:
 s=replace_once(s,'sizeof('+typ+'));\n          r.push_back(addr);','sizeof('+typ+'));\n          if ('+cond+') r.push_back(addr);')
p.write_text(s)
p=P('server/server.cpp')
s=p.read_text()
if 'request.header("Origin")' not in s:
 marker='Server::onRequest(const Request& request, Response& response)\n{'
 s=replace_once(s,marker,marker+'''
  const auto& host = request.header("Host");
  if (!request.header("Origin").empty() || !request.header("Sec-Fetch-Mode").empty() ||
      (host != "localhost:18612" && host != "localhost.:18612" && host != "[::1]:18612" && host != "127.0.0.1:18612")) {
    response.setStatus(HttpServer::HTTP_BAD_REQUEST);
    response.send();
    return;
  }
''')
p.write_text(s)
p=P('server/main.cpp')
s=p.read_text()
if 'DNSServiceBrowse(' not in s:
 s=s.replace('#include <csignal>','''#include <csignal>
#include <dns_sd.h>
#include <unistd.h>
#include <cstdlib>
#include <string>
#include <mach-o/dyld.h>
#include <filesystem>
static void onBrowse(DNSServiceRef, DNSServiceFlags flags, uint32_t, DNSServiceErrorType error, const char* name, const char*, const char*, void *ctx) {
  if (!error && (flags & kDNSServiceFlagsAdd) && name && std::string(name).find("Canon MB5000") != std::string::npos)
    *static_cast<bool*>(ctx)=true;
}
static void waitForNetwork() {
  DNSServiceRef ref=nullptr;
  bool found=false;
  if (!DNSServiceBrowse(&ref,0,0,"_scanner._tcp","local.",onBrowse,&found)) {
    int fd=DNSServiceRefSockFD(ref);
    for (int i=0; !found && i<12 && fd>=0; ++i) {
      fd_set set;
      FD_ZERO(&set); FD_SET(fd,&set);
      struct timeval t={1,0};
      int n=select(fd+1,&set,nullptr,nullptr,&t);
      if(n<0 || (n>0 && DNSServiceProcessResult(ref))) break;
    }
    DNSServiceRefDeallocate(ref);
  }
}''')
 s=s.replace('  Server server(argc, argv);','''  char path[4096]; uint32_t len=sizeof(path);
  if (_NSGetExecutablePath(path,&len)==0) {
    auto dir=std::filesystem::path(path).parent_path().parent_path().parent_path().parent_path();
    if (std::filesystem::exists(dir/"pixma.conf")) setenv("SANE_CONFIG_DIR",dir.c_str(),1);
  }
  const char* defaults[]={argv[0],"--interface=lo0","--listen-port=18612","--web-interface=false","--hotplug=false","--network-hotplug=true","--job-timeout=600","--disclose-version=false",nullptr};
  if (argc==1) { argc=8; argv=const_cast<char**>(defaults); }
  waitForNetwork();
  Server server(argc, argv);''')
 s=s.replace('  return ok ? 0 : -1;', '  if (!ok) sleep(15);\n  return ok ? 0 : -1;')
p.write_text(s)
p=P('server/scanner.cpp')
s=p.read_text()
if 'mpPlaten->mMaxPhysicalHeight = 3508' not in s:
 s=s.replace('      mpPlaten->mSupportedIntents =', '''      // The MB5000 flatbed stops at A4 (877 rows at 75 dpi). Legal is feeder only.
      mpPlaten->mMaxHeight = mpPlaten->mMaxPhysicalHeight = 3508;
      mpPlaten->mSupportedIntents =''')
p.write_text(s)
exec(P('../hires.py').read_text())
P('version.cpp').write_text('const char *GIT_BRANCH="v0.4.16", *GIT_COMMIT_HASH="local", *GIT_REVISION_NUMBER="0.4.16", *BUILD_TIME_STAMP=__DATE__;\n')
files=['version.cpp']+re.findall(r'^    (\w+/\w+\.cpp)$',P('CMakeLists.txt').read_text().split('zeroconf/networkhotplugnotifier.cpp')[-1],re.M)+['zeroconf/mdnspublisher-dnssd.mm','zeroconf/networkhotplugnotifier-macos.mm']
inc=['-I.','-I../sane-local/include','-I../alternate/sane-backends-1.4.0/include','-I../sane-local/include/libusb-1.0']
def compile_one(src):
 obj=src+'.o'
 if not P(obj).exists() or P(src).stat().st_mtime>P(obj).stat().st_mtime:
  subprocess.run(['clang++','-arch','arm64','-std=c++17','-O2','-fno-rtti',*inc,'-c',src,'-o',obj],check=True)
 return obj
with concurrent.futures.ThreadPoolExecutor(5) as t: objs=list(t.map(compile_one,files))
subprocess.run(['clang++','-arch','arm64',*objs,'../alternate/sane-backends-1.4.0/backend/.libs/libsane.a','../alternate/sane-backends-1.4.0/sanei/.libs/libsanei.a','-L../sane-local/lib','-ljpeg','-lpng','-lz','-lusb-1.0','-lobjc','-framework','Foundation','-framework','CoreFoundation','-framework','IOKit','-framework','CFNetwork','-framework','Security','-Wl,-sectcreate,__TEXT,__info_plist,../BridgeInfo.plist','-o','../airsaned'],check=True)
