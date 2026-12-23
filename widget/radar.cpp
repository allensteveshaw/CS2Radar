#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <windowsx.h>
#include <winhttp.h>
#include <shellapi.h>
#include <shlobj.h>
#include <shellscalingapi.h>
#include <wtsapi32.h>
#include <d2d1.h>
#include <dwrite.h>
#include <winrt/Windows.Foundation.Collections.h>
#include <winrt/Windows.Data.Json.h>
#include <wrl/client.h>
#include <filesystem>
#include <map>
#include <vector>
#include <string>
#include <thread>
#include <algorithm>
#include <cmath>
#include <ctime>
#include <fstream>
#include <sstream>
#include <memory>
#include <atomic>
#include "cadence.h"
#include "widget_key.h"

using namespace std;
using Microsoft::WRL::ComPtr;
namespace js=winrt::Windows::Data::Json;
namespace fs=std::filesystem;
using Stamp=long long;
using Serie=map<Stamp,double>;
constexpr int periods[]={1,7,30,90};
constexpr int DAY=86400;
static thread_local Stamp quotaWait=0;
static thread_local DWORD httpStatus=0;
static thread_local int businessCode=0;
constexpr UINT DATA=WM_APP+1,TRAY=WM_APP+2,DESK=WM_APP+3;
static HWND hwnd;
static wstring base,ini,exe;
constexpr Stamp BLOCKED=cadence::disabled;
static int width=342,height=330,rangeIndex=1,alpha=247,hover=-1;
static float scale=1;
static bool compact=false,locked=false,thru=false,suspended=false,hidden=false,tracking=false,lockedSession=false;
static UINT taskbar;
static NOTIFYICONDATAW tray{sizeof(tray)};
static atomic<bool> busy=false;
static Stamp lastAlert=0;
static int alertPct=0,alertHi=0,alertLo=0,alertFast=0;
static bool refreshing=false;
static const wchar_t* cls=L"CS2Radar.Widget.Native.1";
static Stamp now(){return time(nullptr);}
static Stamp day(Stamp t){return (t+28800)/DAY;}
static int px(float x){return int(round(x*scale));}
static wstring fmt(const wchar_t* f,...){
 wchar_t b[512]={};va_list a;va_start(a,f);_vsnwprintf_s(b,512,_TRUNCATE,f,a);va_end(a);return b;
}
static wstring date(Stamp t,bool full=false){
 if(t<=0)return L"—";
 time_t v=t+28800;tm x{};gmtime_s(&x,&v);
 return full?fmt(L"%02d/%02d %02d:%02d",x.tm_mon+1,x.tm_mday,x.tm_hour,x.tm_min):fmt(L"%02d:%02d",x.tm_hour,x.tm_min);
}
static int pref(const wchar_t* k,int fallback=0){return GetPrivateProfileIntW(L"panel",k,fallback,ini.c_str());}
static void save(const wchar_t* k,int v){WritePrivateProfileStringW(L"panel",k,to_wstring(v).c_str(),ini.c_str());}
static atomic<int> dashboardPort=8765;
static wstring key(){
 auto configured=widget::savedKey();
 if(!configured.empty())return configured;
 wchar_t b[4096]={}; DWORD n=sizeof(b);
 if(RegGetValueW(HKEY_CURRENT_USER,L"Environment",L"STEAMDT_API_KEY",RRF_RT_REG_SZ,nullptr,b,&n)!=ERROR_SUCCESS)
   GetEnvironmentVariableW(L"STEAMDT_API_KEY",b,4096);
 wstring s(b);SecureZeroMemory(b,sizeof(b));
 if(s.find_first_of(L"\r\n")!=wstring::npos)return {};
 return s;
}
static double num(js::IJsonValue const& x){
 if(!x)return NAN;
 if(x.ValueType()==js::JsonValueType::Number)return x.GetNumber();
 if(x.ValueType()==js::JsonValueType::String){
  auto s=x.GetString();wchar_t* end=nullptr;double n=wcstod(s.c_str(),&end);
  if(end!=s.c_str()&&!*end)return n;
 }
 return NAN;
}
static double field(js::JsonObject const&o,const wchar_t*k){return o.HasKey(k)?num(o.GetNamedValue(k)):NAN;}
static Stamp stamp(js::IJsonValue const& v){
 double n=num(v);
 if(n>1e12)n/=1000;
 if(n>1e9&&n<5e9)return Stamp(n);
 if(v&&v.ValueType()==js::JsonValueType::String){
  wstring s=v.GetString().c_str();tm t{};int y,m;
  if(swscanf_s(s.c_str(),L"%d-%d-%dT%d:%d:%d",&y,&m,&t.tm_mday,&t.tm_hour,&t.tm_min,&t.tm_sec)==6){
   t.tm_year=y-1900;t.tm_mon=m-1;return _mkgmtime(&t)-(s.find(L"+08:00")!=wstring::npos?28800:0);
  }
 }
 return 0;
}
static bool valid(double v){return isfinite(v)&&v>0&&v<1e8;}
struct Market{
 double value=0,diff=NAN;
 Stamp at=0,checked=0,barsAt=0,retry=0,barRetry=0;
 Stamp attempted=0;
 int limits=0,barLimits=0,lag=cadence::grace;
 Stamp due()const{return cadence::nextFetch(at,checked,attempted,retry,lag);}
 Serie ticks,days;
 int fault=0;
 bool local=false,canOpen=false;
 void add(Stamp t,double v){if(t>0&&valid(v))ticks[t]=v;}
 void normalize(){
  if(!at)return;
  add(at,value);
  while(!ticks.empty()&&(ticks.begin()->first<at-2*DAY||ticks.size()>3000))ticks.erase(ticks.begin());
  while(days.size()>401)days.erase(days.begin());
  if(!isfinite(diff)&&days.count(day(at)-1))diff=value-days.at(day(at)-1);
 }
 double pct(int n=1)const{
  double ref=0;
  if(n==1&&isfinite(diff))ref=value-diff;
  else if(days.count(day(at)-n))ref=days.at(day(at)-n);
  return valid(ref)?(value/ref-1)*100:NAN;
 }
 bool stale()const{return !at||now()-at>900||at-now()>300||fault!=0;}
} market;
static wstring percent(double v){return isfinite(v)?fmt(L"%+.2f%%",v):L"—";}
static void store(const Market& m){
 fs::path path=base+L"market-v1.dat",tmp=base+L"market.tmp";
 ofstream out(tmp);out.precision(16);
 out<<m.at<<' '<<m.value<<' '<<(isfinite(m.diff)?m.diff:-1e9)<<' '<<m.checked<<' '<<m.barsAt<<' '<<m.retry<<' '<<m.barRetry<<' '<<m.fault<<'\n';
 for(auto [t,v]:m.days)out<<"d "<<t<<" "<<v<<"\n";
 for(auto [t,v]:m.ticks)out<<"i "<<t<<" "<<v<<"\n";
 out<<"s "<<m.attempted<<" "<<m.limits<<" "<<m.barLimits<<" "<<m.lag<<"\n";
 out.close();if(out)MoveFileExW(tmp.c_str(),path.c_str(),MOVEFILE_REPLACE_EXISTING);
}
static void restore(){
 ifstream in(fs::path(base+L"market-v1.dat"));Market m;
 if(!(in>>m.at>>m.value>>m.diff>>m.checked>>m.barsAt>>m.retry>>m.barRetry>>m.fault))return;
 if(m.diff==-1e9)m.diff=NAN;
 char c;Stamp t;double v;
 while(in>>c&&m.days.size()+m.ticks.size()<3500){
  if(c=='s'){in>>m.attempted>>m.limits>>m.barLimits>>m.lag;m.lag=clamp(m.lag,cadence::grace,120);break;}
  if(!(in>>t>>v))break;
  if(valid(v))(c=='d'?m.days:m.ticks)[t]=v;
 }
 m.normalize();market=std::move(m);
}
struct Web{
 HINTERNET h;~Web(){if(h)WinHttpCloseHandle(h);}
};
static js::JsonObject request(bool local,bool daily,const wstring& token){
 quotaWait=0;httpStatus=0;businessCode=0;
 Web a{WinHttpOpen(L"CS2RadarWidget/1.0",local?WINHTTP_ACCESS_TYPE_NO_PROXY:WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,nullptr,nullptr,0)};
 if(!a.h)throw 1;
 WinHttpSetTimeouts(a.h,3500,4000,5000,10000);
 Web b{WinHttpConnect(a.h,local?L"127.0.0.1":L"open.steamdt.com",INTERNET_PORT(local?dashboardPort.load():443),0)};
 const auto path=local?L"/api/market?range=1d":daily?L"/open/cs2/broad/v1/kline":L"/open/cs2/broad/v1/index";
 Web c{WinHttpOpenRequest(b.h,daily?L"POST":L"GET",path,nullptr,nullptr,nullptr,local?0:WINHTTP_FLAG_SECURE)};
 DWORD pol=WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
 if(!c.h||!WinHttpSetOption(c.h,WINHTTP_OPTION_REDIRECT_POLICY,&pol,sizeof(pol)))throw 1;
 wstring h=L"Accept: application/json\r\n";
 if(!local)h+=L"Content-Type: application/json\r\nAuthorization: Bearer "+token+L"\r\n";
 char body[]="{\"type\":2}";DWORD len=daily?sizeof(body)-1:0;
 if(!WinHttpSendRequest(c.h,h.c_str(),DWORD(h.size()),len?body:nullptr,len,len,0)||!WinHttpReceiveResponse(c.h,nullptr))throw 1;
 DWORD status=0,size=4;
 WinHttpQueryHeaders(c.h,WINHTTP_QUERY_STATUS_CODE|WINHTTP_QUERY_FLAG_NUMBER,nullptr,&status,&size,nullptr);
 httpStatus=status;
 DWORD delay=0,sz=sizeof(delay);
 if(WinHttpQueryHeaders(c.h,WINHTTP_QUERY_RETRY_AFTER|WINHTTP_QUERY_FLAG_NUMBER,nullptr,&delay,&sz,nullptr)&&delay)
  quotaWait=delay+1LL;
 else{
  SYSTEMTIME dt{};sz=sizeof(dt);FILETIME ft{};
  if(WinHttpQueryHeaders(c.h,WINHTTP_QUERY_RETRY_AFTER|WINHTTP_QUERY_FLAG_SYSTEMTIME,nullptr,&dt,&sz,nullptr)&&SystemTimeToFileTime(&dt,&ft)){
   Stamp target=((Stamp(ft.dwHighDateTime)<<32)+ft.dwLowDateTime)/10000000-11644473600LL;
   if(target>now())quotaWait=target-now()+1;
  }
 }
 if(status==429)throw 2;
 if(status==401||status==403)throw 3;
 if(status!=200)throw 1;
 string data;char buf[8192];DWORD n;
 for(;;){
  if(!WinHttpReadData(c.h,buf,sizeof(buf),&n))throw 1;
  if(!n)break;
  data.append(buf,n);if(data.size()>2000000)throw 4;
 }
 auto j=js::JsonObject::Parse(winrt::to_hstring(data));
 if(!local&&!j.GetNamedBoolean(L"success",false)){
  auto code=field(j,L"errorCode");
  if(isfinite(code)&&abs(code)<2147483647)businessCode=int(code);
  wstring s=j.GetNamedString(L"errorMsg",L"").c_str();
  if(!quotaWait&&j.HasKey(L"errorData")){
   auto meta=j.GetNamedValue(L"errorData");
   if(meta.ValueType()==js::JsonValueType::Object){
    for(auto fieldName:{L"retryAfterSeconds",L"retry_after_s"}){
     auto seconds=field(meta.GetObject(),fieldName);
     if(isfinite(seconds)&&seconds>0&&seconds<31536000){quotaWait=Stamp(ceil(seconds))+1;break;}
    }
   }
  }
  if(s.find(L"上限")!=wstring::npos||s.find(L"配额")!=wstring::npos||s.find(L"频繁")!=wstring::npos||s.find(L"限流")!=wstring::npos)throw 2;
  if(businessCode==4001||s.find(L"凭证")!=wstring::npos||s.find(L"密钥")!=wstring::npos)throw 3;
  throw 4;
 }
 return j;
}

// Numeric diagnostics only. Never record headers, tokens, or response bodies.
static void record(const char* api,int fault,Stamp quote,Stamp due){
 fs::path p(base+L"poll.tsv");
 std::error_code ec;
 auto bytes=fs::file_size(p,ec);
 bool rotate=!ec&&bytes>128*1024;
 ofstream f(p,rotate?ios::trunc:ios::app);
 if(ec||rotate||bytes==0)f<<"time_cn\tapi\thttp\tcode\tfault\tquote_ts\tretry_after_s\tnext_ts\n";
 f<<winrt::to_string(date(now(),true))<<"\t"<<api<<"\t"<<httpStatus<<"\t"<<businessCode<<"\t"<<fault
  <<"\t"<<quote<<"\t"<<quotaWait<<"\t"<<due<<"\n";
}
static void schedule(){
 if(!hwnd)return;
 KillTimer(hwnd,1);
 if(lockedSession||suspended)return;
 Stamp ts=now(),due=market.due();
 // Local-only checks while the provider is cooling down or credentials need attention.
 if(due>ts+cadence::period)due=ts+cadence::period;
 if(market.fault||market.canOpen)due=min(due,ts+65);
 SetTimer(hwnd,1,UINT(clamp(due-ts,1LL,300LL)*1000),nullptr);
}
static void collect(Market& m){
 auto ts=now();m.canOpen=false;m.local=false;
 try{
  auto j=request(true,false,L"");
  if(!j.GetNamedBoolean(L"demo",true)){
   m.canOpen=true;
   auto index=j.GetNamedObject(L"index");Stamp at=stamp(index.GetNamedValue(L"as_of"));
   auto v=field(index,L"value");
   for(auto val:j.GetNamedArray(L"daily")){
    auto ob=val.GetObject();double price=field(ob,L"close");auto t=stamp(ob.GetNamedValue(L"time"));
    if(t&&valid(price))m.days[day(t)]=price;
   }
   for(auto val:j.GetNamedArray(L"kline")){
    auto ob=val.GetObject();auto t=stamp(ob.GetNamedValue(L"time"));if(t<=ts+60)m.add(t,field(ob,L"value"));
   }
   if(at&&at>=m.at&&valid(v)&&at+cadence::period+m.lag>ts&&at<=ts+60){
    if(at!=m.at)m.diff=NAN;
    m.value=v;m.at=at;m.local=true;m.fault=0;m.checked=ts;
   }
  }
 }catch(...){}
 auto token=key();
 if(!m.local&&m.retry==BLOCKED)m.fault=3;
 else if(!m.local&&!m.fault&&m.retry>ts&&m.limits)m.fault=2;
 if(!m.local&&ts>=m.due()){
  m.attempted=ts;httpStatus=0;businessCode=0;quotaWait=0;
  try{
   if(token.empty())throw 5;
   auto d=request(false,false,token).GetNamedObject(L"data");
   auto t=stamp(d.GetNamedValue(L"updateTime"));auto v=field(d,L"broadMarketIndex");
   if(!t||!valid(v)||t<m.at||t>ts+300)throw 4;
   m.lag=cadence::learnLag(t,ts,m.lag);
   m.limits=0;
   m.value=v;m.at=t;m.diff=field(d,L"diffYesterday");m.fault=0;m.retry=0;m.checked=ts;
   try{
    for(auto e:d.GetNamedArray(L"historyMarketIndexList")){
     if(e.ValueType()==js::JsonValueType::Array){
      auto p=e.GetArray();if(p.Size()>1)m.add(stamp(p.GetAt(0)),num(p.GetAt(1)));
     }else{
      auto o=e.GetObject();m.add(stamp(o.GetNamedValue(L"time")),field(o,L"broadMarketIndex"));
     }
    }
   }catch(...){}
  }catch(int i){
   m.fault=i;
   if(i==3)m.retry=BLOCKED;
   else if(i==2)m.retry=cadence::backoff(now(),++m.limits,quotaWait,m.at);
   else m.retry=now()+max(quotaWait,i==5?300LL:65LL);
  }
  catch(...){m.fault=4;m.retry=ts+120;}
  record("index",m.fault,m.at,m.due());
 }
 // The open day is drawn from the latest quote; only completed dates need the bar endpoint.
 auto today=day(m.at);
 bool complete=m.days.count(today-1)&&m.days.count(today-7)&&m.days.count(today-30)&&m.days.count(today-90);
 bool rolled=m.barsAt>0&&day(m.barsAt)<today;
 if(m.at&&!m.fault&&ts>=m.retry&&!token.empty()&&ts>=m.barRetry&&cadence::needBars(ts,m.barsAt,complete,rolled)){
  int failure=0;
  try{
   auto data=request(false,true,token).GetNamedArray(L"data");
   Serie fresh;
   for(auto v:data){
    auto a=v.GetArray();if(a.Size()<3)continue;
    auto t=stamp(a.GetAt(0));double price=num(a.GetAt(2));
    if(t&&valid(price))fresh[day(t)]=price;
   }
   if(fresh.empty())throw 4;
   for(auto [d,v]:fresh)m.days[d]=v;
   m.barsAt=ts;m.barRetry=0;m.barLimits=0;
  }catch(int i){
   failure=i;
   if(i==3){m.barRetry=BLOCKED;m.retry=BLOCKED;m.fault=3;}
   else if(i==2)m.barRetry=cadence::backoff(now(),++m.barLimits,quotaWait,m.at);
   else m.barRetry=now()+max(900LL,quotaWait);
  }catch(...){failure=4;m.barRetry=ts+900;}
  record("daily",failure,m.at,m.barRetry);
 }
 m.normalize();
}
static void refresh(bool manual=false){
 if(suspended||lockedSession||busy.exchange(true))return;
 refreshing=true;
 if(manual){
  if(market.retry==BLOCKED||market.fault==5){market.retry=0;market.attempted=0;}
  if(market.barRetry==BLOCKED)market.barRetry=0;
 }
 if(manual)InvalidateRect(hwnd,nullptr,FALSE);
 thread([m=market]()mutable{
  try{winrt::init_apartment();collect(m);store(m);winrt::uninit_apartment();}
  catch(...){m.fault=4;}
  auto p=new Market(std::move(m));
  if(!PostMessageW(hwnd,DATA,0,(LPARAM)p))delete p;
 }).detach();
}
using namespace D2D1;
static ComPtr<ID2D1Factory> df;
static ComPtr<IDWriteFactory> dw;
static ComPtr<ID2D1DCRenderTarget> rt;
static ComPtr<ID2D1SolidColorBrush> brush;
static void paintBrush(int rgb,float opacity=1){brush->SetColor(ColorF(UINT32(rgb),opacity));}
static constexpr int text1=0xF4F8FF,muted=0x91A4BC,soft=0xC0D0E2,accent=0x66DED2,red=0xFF7284,green=0x47D5A1;
static int color(double v){return !isfinite(v)||v==0?soft:v>0?red:green;}
static void box(float x,float y,float w,float h,float r,int c,float a=1){
 paintBrush(c,a);rt->FillRoundedRectangle(RoundedRect(RectF(x,y,x+w,y+h),r,r),brush.Get());
}
static void line(float x,float y,float xx,float yy,int c,float weight=1,float a=1){
 paintBrush(c,a);rt->DrawLine(Point2F(x,y),Point2F(xx,yy),brush.Get(),weight);
}
static void dot(float x,float y,float r,int c,float a=1){
 paintBrush(c,a);rt->FillEllipse(Ellipse(Point2F(x,y),r,r),brush.Get());
}
static void label(wstring s,float x,float y,float w,float h,float size,int c,bool bold=false,int align=0,bool latin=false){
 ComPtr<IDWriteTextFormat> f;
 dw->CreateTextFormat(latin?L"Segoe UI":L"Microsoft YaHei UI",nullptr,bold?DWRITE_FONT_WEIGHT_SEMI_BOLD:DWRITE_FONT_WEIGHT_NORMAL,DWRITE_FONT_STYLE_NORMAL,DWRITE_FONT_STRETCH_NORMAL,size,L"zh-cn",&f);
 if(!f)return;
 f->SetTextAlignment(align==2?DWRITE_TEXT_ALIGNMENT_TRAILING:align?DWRITE_TEXT_ALIGNMENT_CENTER:DWRITE_TEXT_ALIGNMENT_LEADING);
 f->SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_CENTER);f->SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);
 paintBrush(c);rt->DrawText(s.c_str(),UINT32(s.size()),f.Get(),RectF(x,y,x+w,y+h),brush.Get(),D2D1_DRAW_TEXT_OPTIONS_CLIP);
}
static void logo(float x,float y){
 box(x,y,23,23,7,accent);
 line(x+4,y+15,x+9,y+10,0x122237,2.4f);
 line(x+8,y+10,x+13,y+13,0x122237,2.4f);
 line(x+12,y+13,x+19,y+6,0x122237,2.4f);
}
static void weather(float x,float y,double v){
 if(!isfinite(v))return;
 if(v>0){
  for(int i=0;i<8;i++){
   float a=i*0.78539816f;
   line(x+cosf(a)*8,y+sinf(a)*8,x+cosf(a)*11,y+sinf(a)*11,0xFFCC64,1.6f);
  }
  dot(x,y,5.5f,0xFFCC64);
  if(v>=2)return;
  x+=5;y+=4;
 }
 dot(x-6,y+2,4.2f,soft);dot(x,y,6.5f,soft);dot(x+6,y+2,4.3f,soft);box(x-6,y,12,6,1,soft);
 if(v<-.15)for(int i=-1;i<=1;i++)line(x+i*6,y+8,x+i*6-2,y+12,0x70B5FF,1.6f);
}
static vector<pair<Stamp,double>> chartData(){
 vector<pair<Stamp,double>> out;
 if(!market.at)return out;
 if(rangeIndex==0){
  for(auto p:market.ticks)if(p.first>=market.at-DAY&&p.first<=market.at)out.push_back(p);
 }else{
  for(auto [d,v]:market.days)if(d>=day(market.at)-periods[rangeIndex]&&d<day(market.at))out.emplace_back((d+1)*DAY-28801,v);
  out.emplace_back(market.at,market.value);
 }
 return out;
}
static void chart(float x,float y,float w,float h){
 auto data=chartData();
 if(data.size()<2){
  if(!compact)label(market.at?L"等待更多行情数据":L"等待行情",x,y,w,h,13,muted,false,1);
  return;
 }
 double lo=data.front().second,hi=lo;
 for(auto p:data){lo=min(lo,p.second);hi=max(hi,p.second);}
 int c=color(data.back().second-data.front().second);
 vector<D2D1_POINT_2F> points;
 for(auto [t,v]:data){
  float k=rangeIndex==0?float(t-data.front().first)/float(data.back().first-data.front().first):float(day(t)-day(data.front().first))/float(day(data.back().first)-day(data.front().first));
  points.push_back(Point2F(x+w*k,y+h*(hi==lo?.5f:float(.90-.80*(v-lo)/(hi-lo)))));
 }
 if(!compact)for(int j=0;j<3;j++)line(x,y+h*(.1f+j*.4f),x+w,y+h*(.1f+j*.4f),muted,.7f,.15f);
 ComPtr<ID2D1PathGeometry> g;df->CreatePathGeometry(&g);
 ComPtr<ID2D1GeometrySink> sink;g->Open(&sink);
 sink->BeginFigure(points.front(),D2D1_FIGURE_BEGIN_FILLED);
 sink->AddLines(points.data()+1,UINT32(points.size()-1));
 sink->AddLine(Point2F(x+w,y+h));sink->AddLine(Point2F(x,y+h));
 sink->EndFigure(D2D1_FIGURE_END_CLOSED);sink->Close();
 D2D1_GRADIENT_STOP stops[]={{0,ColorF(UINT32(c),.32f)},{1,ColorF(UINT32(c),.01f)}};
 ComPtr<ID2D1GradientStopCollection> gs;rt->CreateGradientStopCollection(stops,2,&gs);
 ComPtr<ID2D1LinearGradientBrush> fill;
 rt->CreateLinearGradientBrush(LinearGradientBrushProperties(Point2F(x,y),Point2F(x,y+h)),gs.Get(),&fill);
 rt->FillGeometry(g.Get(),fill.Get());
 for(size_t i=1;i<points.size();i++)line(points[i-1].x,points[i-1].y,points[i].x,points[i].y,c,compact?1.6f:2.1f);
 auto p=points.back();dot(p.x,p.y,5,c,.19f);dot(p.x,p.y,2.6f,c);
 if(hover>=0&&!compact){
  int i=0;for(int j=1;j<int(points.size());j++)if(abs(points[j].x-hover)<abs(points[i].x-hover))i=j;
  p=points[i];line(p.x,y,p.x,y+h,soft,1,.65f);dot(p.x,p.y,3.5f,text1);
  float left=clamp(p.x-69,x,x+w-138);
  float top=p.y>y+h/2?y:y+h-24;
  box(left,top,138,24,6,0x354458);
  label(date(data[i].first,true)+fmt(L"   %.2f",data[i].second),left,top,138,24,12,text1,true,1,true);
 }
}

static wstring state(){
 if(lockedSession||suspended)return L"已暂停";
 if(refreshing&&!market.at)return L"连接中";
 switch(market.fault){
 case 1:return L"网络离线";case 2:return L"配额冷却";case 3:return L"凭证无效";case 4:return L"数据异常";case 5:return L"未设密钥";}
 if(!market.at)return L"等待行情";
 if(market.stale())return L"延迟";
 return now()>=market.at+cadence::period+market.lag?L"等新行情":L"已更新";
}
static void draw(HDC dc,RECT bounds){
 if(!rt){
  auto props=RenderTargetProperties(D2D1_RENDER_TARGET_TYPE_SOFTWARE,PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM,D2D1_ALPHA_MODE_IGNORE));
  if(FAILED(df->CreateDCRenderTarget(&props,&rt)))return;
  if(FAILED(rt->CreateSolidColorBrush(ColorF(0.f,0.f,0.f),&brush))){rt.Reset();return;}
 }
 if(FAILED(rt->BindDC(dc,&bounds)))return;
 rt->SetDpi(scale*96,scale*96);rt->BeginDraw();
 rt->Clear(ColorF(0x101722u));
 rt->SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_GRAYSCALE);
 const double v=market.pct();
 const auto index=market.at?fmt(L"%.2f",market.value):L"—";
 const int tone=color(v);
 int live=(suspended||lockedSession||market.stale())?0xEABA6D:accent;
 if(compact){
  logo(12,14);label(L"CS2",43,0,38,50,15,soft,true,0,true);
  label(index,84,0,80,50,20,text1,true,0,true);
  label(percent(v),160,0,72,50,15,tone,true,0,true);
  chart(236,12,47,26);dot(295,25,3,live);
 }else{
  logo(18,16);
  label(L"CS2",49,12,39,30,17,text1,true,0,true);
  label(L"大盘",85,12,48,30,15,text1,true);
  dot(222,27,3,live);
  label(state(),231,14,62,26,12,live);
  for(int i=0;i<3;i++)dot(304.f+i*6,27,1.6f,soft);
  label(index,17,43,180,55,40,text1,true,0,true);
  box(229,55,95,30,8,tone,.13f);label(percent(v),229,54,95,31,18,tone,true,1,true);
  wstring climate=!isfinite(v)?L"暂无趋势":v>=2?L"强势上涨":v>.15?L"温和上涨":v< -2?L"明显下跌":v<-.15?L"温和下跌":L"横盘震荡";
  weather(30,108,v);label(climate,51,97,84,24,13,soft);
  label(isfinite(v)?fmt(L"较昨日  %+.2f",market.value-market.value/(1+v/100)):L"较昨日  —",154,96,170,24,13,tone,false,2);
  chart(19,128,302,78);
  const wchar_t* tabs[]={L"24 时",L"7 日",L"30 日",L"90 日"};
  box(17,215,308,29,8,0x1A2533);
  for(int i=0;i<4;i++){
   if(rangeIndex==i)box(19.f+i*77,217,73,25,6,0x2B414C);
   label(tabs[i],19.f+i*77,216,73,26,12,rangeIndex==i?accent:muted,rangeIndex==i,1);
  }
  for(int i=0;i<3;i++){
   float left=14+i*105.f;double z=market.pct(periods[i+1]);
   label(tabs[i+1],left,249,105,18,11,muted,false,1);
   label(percent(z),left,264,105,24,16,color(z),true,1,true);
   if(i)line(left,254,left,284,muted,.7f,.24f);
  }
  line(18,294,324,294,muted,.7f,.20f);
  label(wstring(market.local?L"CS2Radar   ":L"SteamDT   ")+date(market.at,true)+L" 北京时间",18,296,212,31,11,muted);
  if(market.fault==2&&market.due()>now())label(date(market.due())+L" 自动重试",217,296,106,31,12,live,true,2);
  else label(market.fault==5||market.fault==3?L"连接行情":L"查看详情  ↗",236,296,87,31,12,accent,true,2);
 }
 if(FAILED(rt->EndDraw())){brush.Reset();rt.Reset();}
}
static void notify(const wstring& msg){
 tray.uFlags=NIF_INFO;tray.dwInfoFlags=NIIF_INFO;
 wcscpy_s(tray.szInfoTitle,L"CS2 大盘提醒");wcsncpy_s(tray.szInfo,msg.c_str(),_TRUNCATE);Shell_NotifyIconW(NIM_MODIFY,&tray);
}
static void tip(bool add=false){
 tray.uFlags=NIF_MESSAGE|NIF_TIP|NIF_ICON|NIF_SHOWTIP;
 wstring msg=L"CS2 大盘  "+(market.at?fmt(L"%.2f ",market.value):wstring(L"— "))+percent(market.pct())+L"  "+state()+L"\n行情 "+date(market.at,true)+L"  检查 "+date(market.checked);
 if(!suspended&&!lockedSession&&market.due()!=BLOCKED&&market.due()>now())msg+=L"  下次 "+date(market.due());
 wcsncpy_s(tray.szTip,msg.c_str(),_TRUNCATE);Shell_NotifyIconW(add?NIM_ADD:NIM_MODIFY,&tray);
}
static void alert(const Market& old){
 if(suspended||lockedSession||market.stale()||!old.at||market.at<=old.at||now()-lastAlert<1800)return;
 wstring reason;
 if(alertHi&&market.value>=alertHi&&old.value<alertHi)reason=L"向上突破 "+to_wstring(alertHi);
 if(alertLo&&market.value<=alertLo&&old.value>alertLo)reason=L"向下跌破 "+to_wstring(alertLo);
 auto p=market.pct();
 if(alertPct&&abs(p)>=alertPct&&(!isfinite(old.pct())||abs(old.pct())<alertPct||day(old.at)!=day(market.at)))reason=L"日涨跌达到 "+to_wstring(alertPct)+L"%";
 if(alertFast){
  auto it=market.ticks.lower_bound(market.at-900);
  if(it!=market.ticks.end()&&market.at-it->first>=720&&abs(market.value/it->second-1)*100>=alertFast)reason=L"15 分钟波动达到 "+to_wstring(alertFast)+L"%";
 }
 if(!reason.empty()){notify(reason+fmt(L"\n当前 %.2f   今日 ",market.value)+percent(p));lastAlert=now();save(L"lastAlert",int(lastAlert));}
}
static void remember(){RECT r;GetWindowRect(hwnd,&r);save(L"x",r.left);save(L"y",r.top);}
static void place(int x,int y,bool bottom=true){
 width=compact?306:342;height=compact?50:330;
 POINT pt{x,y};auto monitor=MonitorFromPoint(pt,MONITOR_DEFAULTTONEAREST);
 MONITORINFO mi{sizeof(mi)};GetMonitorInfoW(monitor,&mi);
 UINT dx=96,dy=96;GetDpiForMonitor(monitor,MDT_EFFECTIVE_DPI,&dx,&dy);scale=dx/96.f;
 auto r=mi.rcWork;
 int w=px(float(width)),h=px(float(height));
 x=clamp(x,int(r.left),max(int(r.left),int(r.right)-w));
 y=clamp(y,int(r.top),max(int(r.top),int(r.bottom)-h));
 SetWindowPos(hwnd,bottom?HWND_BOTTOM:nullptr,x,y,w,h,SWP_NOACTIVATE|(bottom?0:SWP_NOZORDER));
 SetWindowRgn(hwnd,CreateRoundRectRgn(0,0,w+1,h+1,px(31),px(31)),TRUE);
 InvalidateRect(hwnd,nullptr,FALSE);
}
static void home(){
 RECT r;SystemParametersInfoW(SPI_GETWORKAREA,0,&r,0);
 scale=GetDpiForSystem()/96.f;
 place(r.right-px(compact?330.f:366.f),r.top+px(34));remember();
}
static void show(){
 hidden=false;ShowWindow(hwnd,SW_SHOWNOACTIVATE);
 SetWindowPos(hwnd,HWND_TOP,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE);
}
static void toggle(){
 RECT r;GetWindowRect(hwnd,&r);compact=!compact;hover=-1;save(L"compact",compact);
 place(r.right-px(compact?306.f:342.f),r.top,false);remember();
}
static const wchar_t* runkey=L"Software\\Microsoft\\Windows\\CurrentVersion\\Run";
static bool autostart(){
 wchar_t v[2048]={};DWORD n=sizeof(v);
 return RegGetValueW(HKEY_CURRENT_USER,runkey,L"CS2RadarWidget",RRF_RT_REG_SZ,nullptr,v,&n)==ERROR_SUCCESS&&v==L"\""+exe+L"\"";
}
static void startSetting(){
 HKEY k;bool on=autostart();
 if(RegCreateKeyExW(HKEY_CURRENT_USER,runkey,0,nullptr,0,KEY_SET_VALUE,nullptr,&k,nullptr)!=ERROR_SUCCESS)return;
 wstring v=L"\""+exe+L"\"";
 if(on)RegDeleteValueW(k,L"CS2RadarWidget");else RegSetValueExW(k,L"CS2RadarWidget",0,REG_SZ,(BYTE*)v.c_str(),DWORD(2*(v.size()+1)));
 RegCloseKey(k);
}
static void openMarket(){
 ShellExecuteW(nullptr,L"open",market.canOpen?fmt(L"http://127.0.0.1:%d/market",dashboardPort.load()).c_str():L"https://www.steamdt.com/",nullptr,nullptr,SW_SHOWNORMAL);
}
static void passthrough(){
 auto ex=GetWindowLongPtrW(hwnd,GWL_EXSTYLE);
 SetWindowLongPtrW(hwnd,GWL_EXSTYLE,thru?ex|WS_EX_TRANSPARENT:ex&~LONG_PTR(WS_EX_TRANSPARENT));
}
static void setupKey(){
 if(DialogBoxW(GetModuleHandleW(nullptr),MAKEINTRESOURCEW(101),hwnd,widget::config)==1)refresh(true);
}
static void menu(POINT p){
 HMENU m=CreatePopupMenu(),op=CreatePopupMenu(),am=CreatePopupMenu();
 auto item=[](HMENU h,int id,wstring s,bool check=false){AppendMenuW(h,MF_STRING|(check?MF_CHECKED:0),id,s.c_str());};
 auto sep=[](HMENU h){AppendMenuW(h,MF_SEPARATOR,0,nullptr);};
 AppendMenuW(m,MF_GRAYED,0,(L"行情 "+date(market.at,true)+L"    检查 "+date(market.checked)).c_str());
 if(!suspended&&market.due()!=BLOCKED&&market.due()>now())
  AppendMenuW(m,MF_GRAYED,0,(L"预计下次获取  "+date(market.due())).c_str());
 item(m,1,L"显示面板");item(m,2,L"极简模式",compact);item(m,3,L"隐藏到托盘");item(m,4,L"打开行情详情");
 sep(m);item(m,12,L"连接 SteamDT…");item(m,5,L"检查行情（遵守限频）");item(m,6,L"暂停更新",suspended);
 item(op,19,L"97%（默认）",alpha==247);
 for(int i=0;i<4;i++)item(op,20+i,to_wstring(100-i*10)+L"%",alpha==255-i*25);
 AppendMenuW(m,MF_POPUP,(UINT_PTR)op,L"面板不透明度");
 auto option=[&](int id,const wchar_t* name,int current,bool pct){
  HMENU h=CreatePopupMenu();item(h,id,L"关闭",!current);
  for(int i=1;i<=(pct?5:7);i++){
   int v=pct?i:int((market.value>0?round(market.value/10)*10:700)+(i-4)*10);
   item(h,id+i,to_wstring(v)+(pct?L"%":L" 点"),v==current);
  }
  AppendMenuW(am,MF_POPUP,(UINT_PTR)h,(wstring(name)+(current?L" · "+to_wstring(current)+(pct?L"%":L""):L"")).c_str());
 };
 option(30,L"日涨跌幅",alertPct,true);option(40,L"15 分钟波动",alertFast,true);
 option(50,L"向上突破",alertHi,false);option(60,L"向下跌破",alertLo,false);
 AppendMenuW(m,MF_POPUP,(UINT_PTR)am,L"行情提醒");
 sep(m);item(m,7,L"锁定位置",locked);item(m,8,L"鼠标穿透（托盘可取消）",thru);item(m,9,L"重置位置");
 item(m,10,L"登录时启动",autostart());sep(m);item(m,11,L"退出桌面大盘");
 SetForegroundWindow(hwnd);
 int c=TrackPopupMenu(m,TPM_RETURNCMD|TPM_RIGHTBUTTON,p.x,p.y,0,hwnd,nullptr);
 DestroyMenu(m);PostMessageW(hwnd,WM_NULL,0,0);
 switch(c){
 case 1:show();break;
 case 2:toggle();show();break;
 case 3:hidden=true;ShowWindow(hwnd,SW_HIDE);break;
 case 4:openMarket();break;
 case 5:refresh(true);break;
 case 6:suspended=!suspended;schedule();if(!suspended)refresh();tip();InvalidateRect(hwnd,nullptr,FALSE);break;
 case 7:locked=!locked;save(L"lock",locked);break;
 case 8:thru=!thru;save(L"thru",thru);passthrough();break;
 case 9:home();show();break;
 case 10:startSetting();break;
 case 11:DestroyWindow(hwnd);break;
 case 12:setupKey();break;
 default:
 if(c>=19&&c<24){alpha=c==19?247:255-(c-20)*25;save(L"alpha",alpha);SetLayeredWindowAttributes(hwnd,0,BYTE(alpha),LWA_ALPHA);}
 if(c>=30){
  int i=c%10,v=c<50||i==0?i:int((market.value>0?round(market.value/10)*10:700)+(i-4)*10);
  if(c<40)save(L"pct",alertPct=v);else if(c<50)save(L"fast",alertFast=v);else if(c<60)save(L"hi",alertHi=v);else save(L"lo",alertLo=v);
 }
 }
}

static HICON radarIcon(){
 BITMAPINFO bi{};bi.bmiHeader={sizeof(BITMAPINFOHEADER),32,-32,1,32,BI_RGB};
 void* pixels=nullptr;auto colorBmp=CreateDIBSection(nullptr,&bi,DIB_RGB_COLORS,&pixels,nullptr,0);
 auto bit=CreateBitmap(32,32,1,1,nullptr);
 for(int y=0;y<32;y++)for(int x=0;x<32;x++){
  int edge=min({x,y,31-x,31-y});
  int graph=x<13?26-x:x<19?x:38-x;
  ((DWORD*)pixels)[32*y+x]=(edge<2&&(x<4||x>27)&&(y<4||y>27))?0:((x>4&&x<28&&abs(y-graph)<=2)?0xff102130:0xff66ded2);
 }
 ICONINFO info{TRUE,0,0,bit,colorBmp};auto ic=CreateIconIndirect(&info);DeleteObject(bit);DeleteObject(colorBmp);return ic;
}
static void snapshot(wstring path){
 int w=px(float(width)),h=px(float(height));
 BITMAPINFO bi{};bi.bmiHeader={sizeof(BITMAPINFOHEADER),w,-h,1,32,BI_RGB};
 auto dc=CreateCompatibleDC(nullptr);void* pixels=nullptr;
 auto b=CreateDIBSection(dc,&bi,DIB_RGB_COLORS,&pixels,nullptr,0);auto old=SelectObject(dc,b);
 draw(dc,{0,0,w,h});
 BITMAPFILEHEADER head{};head.bfType=0x4d42;head.bfOffBits=sizeof(head)+sizeof(BITMAPINFOHEADER);head.bfSize=head.bfOffBits+4*w*h;
 ofstream f(fs::path(path),ios::binary);f.write((char*)&head,sizeof(head));f.write((char*)&bi.bmiHeader,sizeof(BITMAPINFOHEADER));f.write((char*)pixels,4*w*h);
 SelectObject(dc,old);DeleteObject(b);DeleteDC(dc);
}
static void CALLBACK foreground(HWINEVENTHOOK,DWORD,HWND h,LONG,LONG,DWORD,DWORD){
 wchar_t n[64]{};GetClassNameW(h,n,64);
 if(!wcscmp(n,L"Progman")||!wcscmp(n,L"WorkerW"))PostMessageW(hwnd,DESK,0,0);
}
static LRESULT CALLBACK proc(HWND h,UINT msg,WPARAM w,LPARAM l){
 static bool down=false,drag=false;static POINT origin;static RECT initial;
 int x=int(GET_X_LPARAM(l)/scale),y=int(GET_Y_LPARAM(l)/scale);
 if(msg==taskbar&&taskbar){tip(true);return 0;}
 switch(msg){
 case WM_ERASEBKGND:return 1;
 case WM_PAINT:{PAINTSTRUCT ps;RECT r;GetClientRect(h,&r);auto dc=BeginPaint(h,&ps);draw(dc,r);EndPaint(h,&ps);return 0;}
 case WM_LBUTTONDBLCLK:down=false;ReleaseCapture();toggle();return 0;
 case WM_LBUTTONDOWN:
 down=true;drag=false;SetCapture(h);GetCursorPos(&origin);GetWindowRect(h,&initial);return 0;
 case WM_CAPTURECHANGED:down=false;return 0;
 case WM_MOUSEMOVE:{
  if(down&&!locked){
   POINT cur;GetCursorPos(&cur);int dx=cur.x-origin.x,dy=cur.y-origin.y;
   if(abs(dx)+abs(dy)>px(4))drag=true;
   if(drag)SetWindowPos(h,nullptr,initial.left+dx,initial.top+dy,0,0,SWP_NOSIZE|SWP_NOACTIVATE|SWP_NOZORDER);
  }
  if(!tracking){TRACKMOUSEEVENT e{sizeof(e),TME_LEAVE,h,0};TrackMouseEvent(&e);tracking=true;}
  int at=!compact&&!down&&y>=124&&y<=211?x:-1;
  if(hover!=at){hover=at;InvalidateRect(h,nullptr,FALSE);}
  return 0;}
 case WM_MOUSELEAVE:tracking=false;hover=-1;InvalidateRect(h,nullptr,FALSE);return 0;
 case WM_LBUTTONUP:{
  if(!down)return 0;
  down=false;ReleaseCapture();
  if(drag){RECT r;GetWindowRect(h,&r);place(r.left,r.top,false);remember();return 0;}
  if(!compact&&x>=290&&y<50){POINT p;GetCursorPos(&p);menu(p);}
  else if(!compact&&y>=214&&y<=245&&x>=17&&x<325){rangeIndex=(x-17)/77;save(L"span",rangeIndex);InvalidateRect(h,nullptr,FALSE);}
  else if(!compact&&x>=220&&y>=294&&!(market.fault==2&&market.due()>now())){if(market.fault==5||market.fault==3)setupKey();else openMarket();}
  return 0;}
 case WM_RBUTTONUP:{POINT p;GetCursorPos(&p);menu(p);return 0;}
 case TRAY:
 if(l==WM_RBUTTONUP||l==WM_CONTEXTMENU){POINT p;GetCursorPos(&p);menu(p);}
 else if(l==WM_LBUTTONUP)show();
 return 0;
 case DESK:
 if(!hidden){if(IsIconic(h))ShowWindow(h,SW_SHOWNOACTIVATE);SetWindowPos(h,HWND_BOTTOM,0,0,0,0,SWP_NOSIZE|SWP_NOMOVE|SWP_NOACTIVATE|SWP_SHOWWINDOW);}
 return 0;
 case WM_APP+9:
 if(w>0&&w<=65535){dashboardPort=int(w);refresh();}
 show();return 0;
 case WM_DISPLAYCHANGE:case WM_DPICHANGED:
 if(hwnd&&!down){RECT r;GetWindowRect(h,&r);place(r.left,r.top);}
 return 0;
 case WM_TIMER:if(w==1){KillTimer(h,1);refresh();}return 0;
 case WM_WTSSESSION_CHANGE:
 if(w==WTS_SESSION_LOCK){lockedSession=true;KillTimer(h,1);}
 if(w==WTS_SESSION_UNLOCK){lockedSession=false;refresh();}
 return 0;
 case WM_POWERBROADCAST:if(w==PBT_APMRESUMEAUTOMATIC)refresh();return TRUE;
 case DATA:{
  unique_ptr<Market> n((Market*)l);auto old=std::move(market);market=std::move(*n);
  busy=false;refreshing=false;alert(old);tip();schedule();
  if(!hidden)InvalidateRect(h,nullptr,FALSE);
  return 0;}
 case WM_DESTROY:KillTimer(h,1);Shell_NotifyIconW(NIM_DELETE,&tray);WTSUnRegisterSessionNotification(h);PostQuitMessage(0);return 0;
 }
 return DefWindowProcW(h,msg,w,l);
}
int WINAPI wWinMain(HINSTANCE inst,HINSTANCE,LPWSTR args,int){
 SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
 winrt::init_apartment(winrt::apartment_type::single_threaded);
 int supplied=0;
 if(!wcsncmp(args,L"--dashboard=",12)||!wcsncmp(args,L"--check-api=",12)){
  wchar_t* end=nullptr;long port=wcstol(args+12,&end,10);
  if(port<1||port>65535||*end)return 6;
  dashboardPort=supplied=int(port);
  if(!wcsncmp(args,L"--check-api=",12)){
   try{
    auto payload=request(true,false,L"");
    payload.GetNamedObject(L"index");payload.GetNamedArray(L"daily");payload.GetNamedArray(L"kline");
    return payload.GetNamedBoolean(L"demo",true)?8:0;
   }catch(...){return 7;}
  }
 }
 wchar_t buf[4096]{};GetModuleFileNameW(nullptr,buf,4096);exe=buf;
 SHGetFolderPathW(nullptr,CSIDL_LOCAL_APPDATA,nullptr,0,buf);base=wstring(buf)+L"\\CS2RadarWidget\\";
 CreateDirectoryW(base.c_str(),nullptr);ini=base+L"settings.ini";widget::keyPath=base+L"steamdt.dpapi";
 restore();compact=pref(L"compact");locked=pref(L"lock");thru=pref(L"thru");alpha=clamp(pref(L"alpha",247),175,255);
 rangeIndex=clamp(pref(L"span",1),0,3);alertPct=pref(L"pct");alertFast=pref(L"fast");alertHi=pref(L"hi");alertLo=pref(L"lo");lastAlert=pref(L"lastAlert");
 if(FAILED(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED,df.GetAddressOf()))||
    FAILED(DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED,__uuidof(IDWriteFactory),(IUnknown**)dw.GetAddressOf())))return 2;
 if(!wcscmp(args,L"--preview")){
  compact=false;rangeIndex=1;snapshot(base+L"preview.bmp");compact=true;width=306;height=50;snapshot(base+L"compact.bmp");return 0;
 }
 auto mutex=CreateMutexW(nullptr,FALSE,L"Local\\CS2Radar.Widget.Native.1");
 if(GetLastError()==ERROR_ALREADY_EXISTS){if(auto h=FindWindowW(cls,nullptr))PostMessageW(h,WM_APP+9,supplied,0);return 0;}
 if(!wcscmp(args,L"--fetch")){
  collect(market);store(market);return market.fault;
 }
 WNDCLASSW wc{};wc.style=CS_DBLCLKS;wc.hInstance=inst;wc.lpfnWndProc=proc;wc.hCursor=LoadCursorW(nullptr,IDC_ARROW);wc.hIcon=radarIcon();wc.lpszClassName=cls;
 RegisterClassW(&wc);
 hwnd=CreateWindowExW(WS_EX_TOOLWINDOW|WS_EX_LAYERED|WS_EX_NOACTIVATE,cls,L"CS2Radar Widget",WS_POPUP,0,0,342,330,nullptr,nullptr,inst,nullptr);
 if(!hwnd)return 3;
 SetLayeredWindowAttributes(hwnd,0,BYTE(alpha),LWA_ALPHA);passthrough();
 if(pref(L"x",-99999)==-99999)home();else place(pref(L"x"),pref(L"y"));
 taskbar=RegisterWindowMessageW(L"TaskbarCreated");
 tray.hWnd=hwnd;tray.uID=1;tray.uCallbackMessage=TRAY;tray.hIcon=wc.hIcon;tip(true);
 WTSRegisterSessionNotification(hwnd,NOTIFY_FOR_THIS_SESSION);
 auto hook=SetWinEventHook(EVENT_SYSTEM_FOREGROUND,EVENT_SYSTEM_FOREGROUND,nullptr,foreground,0,0,WINEVENT_OUTOFCONTEXT|WINEVENT_SKIPOWNPROCESS);
 ShowWindow(hwnd,SW_SHOWNOACTIVATE);SetWindowPos(hwnd,HWND_BOTTOM,0,0,0,0,SWP_NOACTIVATE|SWP_NOMOVE|SWP_NOSIZE);
 schedule();
 if(supplied||now()>=market.due()||market.fault)refresh();
 MSG msg;while(GetMessageW(&msg,nullptr,0,0)>0){TranslateMessage(&msg);DispatchMessageW(&msg);}
 UnhookWinEvent(hook);CloseHandle(mutex);DestroyIcon(wc.hIcon);return 0;
}
