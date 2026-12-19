import {Link} from 'react-router-dom';
import {useState} from 'react';
import {History,type Bar} from '../components/market/History';
import {useApi,useToast,ErrorBox} from '../components/common/Ui';
import {apiPost,errorMessage} from '../api/client';
import {fmtSignedPct,fmtTime,trendClass} from '../lib/format';

interface Market {
  index:{value:number|null;as_of:string|null};
  daily:Bar[];weekly:Bar[];demo:boolean;kline:{time:string;value:number}[];
}
export default function MarketPage({configured}:{configured?:boolean}){
  const {data,error,reload}=useApi<Market>('/market?range=all');
  const [busy,setBusy]=useState(false);
  const toast=useToast();
  async function refresh(){
    setBusy(true);
    try {
      await apiPost('/sync/refresh',{scope:'market'});
      toast('已提交大盘更新，行情返回后将自动显示','ok');
      window.setTimeout(()=>void reload(),6000);
    } catch(e){toast(errorMessage(e),'err')}
    finally{setBusy(false)}
  }
  const bars=data?.daily?.length?data.daily:(data?.kline??[]).map(b=>({time:b.time,close:b.value,open:0,low:0,high:0}));
  const current=data?.index?.value;
  const last=bars[bars.length-1];
  const day=(s:string)=>Math.floor((Date.parse(s)+28800000)/86400000);
  return <>
    <header className="page-head"><div><h1>市场大盘</h1><div className="sub">SteamDT 综合指数 · 北京时间 {fmtTime(data?.index?.as_of)}</div></div>
      <div className="row wrap"><Link className="btn" to="/research">查饰品 →</Link>
      {!data?.demo&&(configured===false?<Link className="btn primary" to="/start?step=market">连接行情 →</Link>:<button className="btn primary" disabled={busy} onClick={refresh}>刷新行情</button>)}</div>
    </header>
    {error&&<ErrorBox message={error} onRetry={reload}/>}
    {data?.demo&&<p className="notice warn">演示模式 · 模拟行情</p>}
    {data&&!data.demo&&configured===false&&!bars.length?<section className="panel"><h2>想看真实大盘？</h2><p>只需连接 SteamDT，无需导入库存或开通 AI。也可以点右上角「演示模式」先体验图表。</p><Link to="/start?step=market">带我连接行情 →</Link></section>:data&&<section className="panel">
      <div className="market-stats">
        <div>当前指数<strong>{current==null?'—':Number(current).toFixed(2)}</strong></div>
        {[7,30,90].map(n=>{
          const past=last&&bars.find(b=>day(b.time)===day(last.time)-n);
          const v=past&&+past.close>0?+last.close/+past.close-1:null;
          return <div key={n}>{n} 日涨跌<strong className={trendClass(v)}>{fmtSignedPct(v)}</strong></div>;
        })}
      </div>
      <History daily={bars} weekly={data.weekly} unit=""/>
    </section>}
  </>;
}
