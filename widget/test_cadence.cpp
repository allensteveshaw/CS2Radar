#include "cadence.h"
#include <iostream>
#include <cstdlib>
using namespace cadence;
int main(){
 int checks=0;
 auto expect=[&](bool ok,const char* name){
  if(!ok){std::cerr<<"FAILED "<<name<<"\n";std::exit(1);}
  ++checks;
 };
 constexpr Time t=1798011610; // sample at 15:40:10 Beijing
 expect(nextFetch(0,0,0,0)==0,"initial");
 expect(nextFetch(t,t+110,t+110,0)==t+345,"first aligned tick");
 expect(nextFetch(t,t+330,t+330,0)==t+395,"no near-boundary burst");
 expect(nextFetch(t,t+345,t+345,0,learnLag(t,t+345,45))==t+670,"late publication");
 expect(nextFetch(t,t+355,t+45,0,70)==t+370,"local cache does not consume remote slot");
 expect(learnLag(t,t+900,120)==120,"lag cap");
 expect(nextFetch(t,t+45,t+45,disabled)==disabled,"credential hold");
 expect(nextFetch(t,t+45,t+45,t+3600)==t+3600,"manual cannot skip hold");
 expect(backoff(t,1,127,t)==t+127,"retry-after");
 expect(backoff(t+45,1,0,t)==t+345,"first cooldown");
 expect(backoff(t+45,2,0,t)==t+645,"second cooldown");
 expect(backoff(t+45,6,0,t)==t+4845,"bounded growth");
 expect(!needBars(t,t-900,true,false),"no redundant daily bars");
 expect(needBars(t,t-86400,true,true),"new day");
 expect(needBars(t,0,false,false),"missing history");
 expect(!needBars(t,t-100,false,false),"partial history rate gate");
 expect(needBars(t,t-3600,false,false),"history repair");
 Time quote=t,checked=t+45,attempted=checked;
 int calls=0;
 for(Time now=t+46;now<=t+86445;now++){
  if(now>=nextFetch(quote,checked,attempted,0)){
   ++calls;quote+=period;checked=attempted=now;
  }
 }
 expect(calls==288,"one day with continuous manual refresh");
 std::cout<<checks<<" checks passed; simulated index calls/day: "<<calls<<"\n";
}
