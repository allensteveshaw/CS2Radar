#pragma once
#include <algorithm>
#include <limits>

namespace cadence {
using Time = long long;
constexpr Time disabled = (std::numeric_limits<Time>::max)();
constexpr int period = 300;
constexpr int grace = 45;
constexpr int minGap = 65;
// SteamDT samples observed at hh:mm:10 every five minutes, Beijing time.
// Align with the returned timestamp even if publication shifts later.
inline Time nextSlot(Time time, Time quote=0,int lag=grace) {
 const Time phase = (quote>0 ? quote%period : 10) + lag;
 return ((time-phase)/period+1)*period+phase;
}
inline Time nextFetch(Time quote,Time checked,Time lastAttempt,Time blockUntil,int lag=grace){
 if(blockUntil==disabled)return disabled;
 Time due = std::max(blockUntil, lastAttempt>0 ? lastAttempt+minGap : 0LL);
 if(!quote)return due;
 // Never issue a second direct request for a publication slot, even if
 // the provider delivered the previous sample or the user clicks refresh.
 if(checked==lastAttempt&&checked>0)
  due=std::max(due,nextSlot(checked,quote,grace)+(lag-grace));
 return std::max(due,quote+period+lag);
}
inline int learnLag(Time sample,Time request,int lag){
 // Shift the *next* poll later if last period's data was still being served.
 if(request-sample>=period)return std::min(120,lag+25);
 return lag;
}
inline Time backoff(Time now, int consecutive, Time explicitWait,Time quote){
 if(explicitWait>0)return now+explicitWait;
 // Wait at least one interval. Accept up to 15 seconds of network latency when aligning.
 int n=std::clamp(consecutive,1,5);
 Time delay=period*(1LL<<(n-1));
 return std::max(now+delay,nextSlot(now+delay-15,quote));
}
inline bool needBars(Time now,Time last,bool complete,bool rolled){
 if(last<=0)return !complete;
 if(rolled)return now-last>=period;
 return !complete&&now-last>=3600;
}
}
