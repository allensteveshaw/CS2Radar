import {useEffect,useState} from 'react';
import {Link,useSearchParams} from 'react-router-dom';
import {apiPost,errorMessage} from '../../api/client';
import {useApi,useInterval,useToast,ErrorBox} from '../common/Ui';
import {fmtMoney,fmtCnyYuan,fmtSignedPct,fmtPct,fmtTime,PLATFORM_NAMES} from '../../lib/format';
import {History,type Bar} from './History';
import './research.css';

interface Hit {name:string;zh?:string;image?:string;color?:string}
interface Item {
  name:string; display?:Omit<Hit,'name'>; median_cents:number|null;bid_cents:number|null;
  quotes:{platform:string;sell_price_cents:number;bid_price_cents:number;excluded_bid_cents?:number;update_time:string;sell_count:number;bid_count:number}[];
  average_7d?:{price_cents:number;fetched_at:string;currency_assumed:boolean};daily_bars:Bar[];
  advice:{action:string;title:string;metrics:{days:number;fresh:number;rank?:number;spread?:number;ma5?:number;ma20?:number;week?:number;broad?:number};
    reasons:string[];blockers:string[];risk:string;trigger:string;as_of:string};
  prompt:string;demo:boolean;token_plan:boolean;ai_enabled:boolean;last_review?:Review;
}
type Review={mode:string;model?:string;content:string;note?:string;at?:string;changed?:boolean;cached?:boolean};
const path=(name:string)=>'/market/research?name='+encodeURIComponent(name);
function Icon({hit}:{hit:Hit}){
  return hit.image?<img src={hit.image} alt="" loading="lazy" referrerPolicy="no-referrer" onError={e=>e.currentTarget.hidden=true}/>:null;
}
function Advice({item}:{item:Item}){
  const a=item.advice,m=a.metrics;
  const toast=useToast();
  const [copy,setCopy]=useState('');
  const [busy,setBusy]=useState(false);
  const [latest,setReview]=useState<(Review & {at:string;prompt:string})|null>(null);
  const review=latest&&(!item.last_review?.at||item.last_review.at<latest.at)?latest:item.last_review;
  const changed=review?.changed||(review===latest&&latest&&latest.prompt.split('"as_of"')[0]!==item.prompt.split('"as_of"')[0]);
  async function analyze(){
    setBusy(true);
    try{
      const r=await apiPost<Review>('/ai/analyze',{subject:item.name});
      if(r.cached)toast('行情依据未变，已复用 15 分钟内的解读，未再次计费','ok');
      setReview({...r,at:r.at||a.as_of,prompt:item.prompt});
    }catch(e){toast(errorMessage(e),'err')}finally{setBusy(false)}
  }
  async function copyPrompt(){
    try{ await navigator.clipboard.writeText(item.prompt); toast('已复制脱敏行情，可粘贴给 OpenCode 中的 DeepSeek 1214','ok');setCopy('') }
    catch{setCopy(item.prompt)}
  }
  return <section className="panel advice" style={{marginBottom:12}}>
    <div className="row wrap"><span className="badge">{item.demo?'模拟 · ':''}量化判断</span>
      <strong style={{fontSize:19}}>{a.title}</strong>
      <span className="muted small">近 24 小时 {m.fresh} 个有效平台 · {m.days} 日连续收盘</span></div>
    {a.blockers.length>0&&<p className="notice warn">{a.blockers.join(' · ')}</p>}
    {m.rank!=null&&<>
      <div className="market-stats compact">
        <div>历史分位<strong>{fmtPct(m.rank)}</strong></div>
        <div>五日均线<strong>{fmtCnyYuan(m.ma5)}</strong></div>
        <div>二十日均线<strong>{fmtCnyYuan(m.ma20)}</strong></div>
        <div>买卖价差<strong>{fmtPct(m.spread)}</strong></div>
      </div>
      <div className="rank-bar"><i style={{left:(m.rank*100)+'%'}}/></div>
      <div className="row small muted" style={{justifyContent:'space-between'}}><span>低位 20%</span><span>高位 80%</span></div>
    </>}
    <p>{a.reasons.join(' ')}</p>
    <p className="next-step"><b>下一步　</b>{a.trigger}</p>
    <p className="muted small">{a.risk} 分位与均线仅供参考，系统不会交易。</p>
    {!item.demo&&<>
      <div className="row wrap">
        {item.ai_enabled&&<button className="btn primary" disabled={busy||!!a.blockers.length} onClick={analyze}>{busy?'分析中…':'DeepSeek 分析一次'}</button>}
        <button className="btn" onClick={copyPrompt}>复制 1214 复核材料</button>
        <Link className="small" to="/settings">AI 设置与用量</Link>
      </div>
      <div className="muted small" style={{marginTop:8}}>
        {item.token_plan?'Token Plan · 复制后运行 scripts/open-review-1214.bat，在 OpenCode 中粘贴并发送。':item.ai_enabled?(a.blockers.length?'需先核实数据，暂不发起付费分析。':'点击分析会向已配置的标准 API 发送脱敏行情，按量计费。'):'网页直连未启用，可复制材料手动复核。'}
      </div>
      {copy&&<textarea className="input" aria-label="手动复制材料" readOnly rows={6} value={copy} onFocus={e=>e.target.select()}/>}
      {review&&<div className="next-step"><b>{review.mode==='ai'?review.model+' · AI 解读':'仅规则判断 · '+review.note}</b>　{fmtTime(review.at)}
        <p style={{whiteSpace:'pre-wrap'}}>{review.content}</p>
        {changed&&<small>行情已变化，以上为上次分析。</small>}
      </div>}
    </>}
  </section>;
}
export function HoldingAdvice({name}:{name:string}){
  const {data,error,reload}=useApi<Item>(path(name));
  return data?<Advice item={data}/>:error?<ErrorBox message={error} onRetry={reload}/>:null;
}

function Detail({name,requested,refresh,configured}:{name:string;requested:number;refresh:()=>void;configured?:boolean}){
  const {data:d,error,reload,loading}=useApi<Item>(path(name));
  const toast=useToast();
  const [now,setNow]=useState(Date.now);
  useInterval(()=>{setNow(Date.now());if(!loading)void reload()},requested>0&&now-requested<35000?4000:null);
  async function watch(){
    try{await apiPost('/watchlist',{market_hash_name:name,target_price_cny:null});toast('已加入自选','ok')}
    catch(e){toast(errorMessage(e),'err')}
  }
  if(!d)return error?<ErrorBox message={error} onRetry={reload}/>:<p>正在读取行情…</p>;
  return <>
    {error&&<ErrorBox message={error} onRetry={reload}/>}
    <section className="panel">
      <div className="row wrap">
        <div className="research-hit current"><Icon hit={{...d.display,name}}/><div><h2>{d.display?.zh||name}</h2><span className="muted">{name}</span></div></div>
        <button className="btn" onClick={watch}>＋ 自选</button>
        {!d.demo&&(configured===false?<Link to="/start?step=market" className="btn primary">连接行情 →</Link>:<button className="btn primary" onClick={refresh} disabled={requested>0&&now-requested<10000}>刷新报价</button>)}
      </div>
      {!d.demo&&configured===false&&!d.quotes.length?<p>已找到饰品。连接 SteamDT 后可查看报价、历史走势和本地分析。<Link to="/start?step=market">带我设置 →</Link></p>:<>
      <div className="market-stats">
        <div>在售中位价<strong>{fmtMoney(d.median_cents)}</strong></div>
        <div>最高有效求购<strong>{fmtMoney(d.bid_cents)}</strong></div>
        <div>七日均价<strong>{fmtMoney(d.average_7d?.price_cents)}</strong></div>
        <div>近七日涨跌<strong>{fmtSignedPct(d.advice.metrics.week)}</strong></div>
      </div>
      <div className="muted small">{d.demo?'演示行情':'SteamDT · 本地缓存'}　{d.average_7d?'均价采于 '+fmtTime(d.average_7d.fetched_at)+(d.average_7d.currency_assumed?' · 按人民币计':''):''}
        {!d.quotes.length&&' 暂无平台报价，刷新后按配额更新。'}</div>
      </>}
    </section>
    {!d.demo&&configured===false&&!d.quotes.length?null:<><Advice item={d}/>
    <section className="panel"><h3 className="panel-title">价格历史 · 人民币</h3><History daily={d.daily_bars}/></section>
    </>}
    {!!d.quotes.length&&<section className="panel"><h3 className="panel-title">分平台报价</h3>
      <div style={{overflowX:'auto'}}><table className="data" style={{width:'100%'}}>
        <thead><tr><th>平台</th><th>在售</th><th>在售数</th><th>求购</th><th>求购数</th><th>北京时间</th></tr></thead>
        <tbody>{d.quotes.map(q=><tr key={q.platform}>
          <td>{PLATFORM_NAMES[q.platform]||q.platform}</td><td>{fmtMoney(q.sell_price_cents||null)}</td><td>{q.sell_count??'—'}</td>
          <td>{q.excluded_bid_cents?<span style={{color:'var(--warn)'}}>已排除 {fmtMoney(q.excluded_bid_cents)}</span>:fmtMoney(q.bid_price_cents||null)}</td>
          <td>{q.bid_count??'—'}</td><td>{fmtTime(q.update_time)}</td></tr>)}</tbody>
      </table></div>
      <p className="muted small">同平台求购高于在售时，异常求购价不用于变现估值。</p>
    </section>}
  </>;
}
export function ItemLookup({configured}:{configured?:boolean}){
  const [params,setParams]=useSearchParams();
  const name=params.get('name')||'AK-47 | Redline (Field-Tested)';
  const [q,setQ]=useState('');
  const [results,setResults]=useState<{total:number;items:Hit[]}|null>(null);
  const [error,setError]=useState('');
  const [req,setReq]=useState({name:'',time:0});
  const toast=useToast();
  useEffect(()=>{
    setResults(null);setError('');
    if(!q.trim())return;
    const ctl=new AbortController();
    const id=window.setTimeout(async()=>{
      try{
        const r=await fetch('/api/market/search?q='+encodeURIComponent(q.trim()),{signal:ctl.signal});
        if(!r.ok)throw new Error('目录查询失败');
        const j=await r.json();if(!ctl.signal.aborted)setResults(j);
      }catch(e){if(!ctl.signal.aborted)setError(errorMessage(e))}
    },220);
    return ()=>{ctl.abort();window.clearTimeout(id)};
  },[q]);
  async function refresh(subject:string){
    if(req.name===subject&&Date.now()-req.time<10000)return;
    setReq({name:subject,time:Date.now()});
    try{
      const r=await apiPost<{queued:number;demo:boolean}>('/sync/refresh',{scope:'research',market_hash_name:subject});
      toast(r.demo?'演示模式仅显示本地数据':r.queued?'已提交报价、七日均价和日线更新，等待 SteamDT 返回':'已有请求或正在冷却，稍后自动更新','info');
    }catch(e){toast(errorMessage(e),'err')}
  }
  function select(hit:Hit){
    setParams({name:hit.name});setQ('');if(configured)void refresh(hit.name);
  }
  return <div className="research-page">
    <header className="page-head"><div><h1>查饰品</h1><div className="sub">按名称、皮肤与磨损搜索，选中后更新行情</div></div><Link to="/market">查看大盘 →</Link></header>
    <section className="panel">
      <div className="row"><input className="input" style={{flex:1,minWidth:0}} value={q} maxLength={180} type="search"
        placeholder="如 AK 红线 久经、火神、Butterfly Fade" aria-label="搜索饰品" onChange={e=>setQ(e.target.value)}
        onKeyDown={e=>{if(e.key==='Escape')setQ('');if(e.key==='Enter'&&!e.nativeEvent.isComposing&&results?.items.length===1)select(results.items[0])}}/>
        {q&&<button className="btn" onClick={()=>setQ('')}>收起</button>}</div>
      <div className="row wrap" style={{marginTop:10}}>{['火神','红线 久经','爪子刀','蝴蝶刀 渐变','印花'].map(x=><button className="btn sm" key={x} onClick={()=>setQ(x)}>{x}</button>)}</div>
      {q.trim()&&<div className="search-list">
        <p className="muted small">{error||(results?results.total?'匹配 '+results.total+' 款 · 显示前 '+results.items.length+' 款，请核对磨损和版本':'目录中暂无匹配，请尝试英文名或减少关键词':'正在查询本地目录…')}</p>
        {results?.items.map(h=><button key={h.name} className="research-hit" onClick={()=>select(h)}><Icon hit={h}/>
          <div><b>{h.zh||h.name}</b><div className="muted small">{h.name}</div></div></button>)}
      </div>}
    </section>
    <Detail name={name} key={name} configured={configured} requested={req.name===name?req.time:0} refresh={()=>void refresh(name)}/>
  </div>;
}
