import {useMemo, useState} from 'react';
import { Chart, baseTooltip, CHART_COLORS as C } from '../common/Chart';
import type { EChartsOption } from 'echarts';
import {fmtSignedPct, trendClass} from '../../lib/format';

export interface Bar {time:string;open:string|number;close:string|number;low:string|number;high:string|number}
type Mode='candlestick'|'line'|'boxplot';
const cn=(t:string)=>new Date(Date.parse(t)+28800000).toISOString().slice(0,10);
const dayMs=86400000;
function quantile(a:number[],p:number){
  const at=(a.length-1)*p, lo=Math.floor(at);
  return a[lo]+(a[Math.ceil(at)]-a[lo])*(at-lo);
}
const modes=[['candlestick','K 线'],['line','走势'],['boxplot','箱线图']] as const;
export function History({daily,weekly,unit='¥'}:{daily:Bar[]; weekly?:Bar[]; unit?:string}) {
  const [week,setWeek]=useState(false);
  const [mode,setMode]=useState<Mode>('candlestick');
  const [period,setPeriod]=useState(90);
  const [from,setFrom]=useState('');
  const [to,setTo]=useState('');
  const [zoom,setZoom]=useState([0,100]);
  const bars=week ? weekly??[] : daily;
  const source=JSON.stringify(bars);
  const all=useMemo(()=>(JSON.parse(source) as Bar[]).filter(b=>Number.isFinite(Date.parse(b.time)) && Number(b.close)>0)
    .map(b=>({date:cn(b.time),close:+b.close,ohlc:[b.open,b.close,b.low,b.high].map(Number)})),[source]);
  const first=all[0]?.date||'',last=all[all.length-1]?.date||'';
  const start=from || (last && period>0 ? new Date(Date.parse(last)-(period-1)*dayMs).toISOString().slice(0,10):first);
  const end=to||last;
  const visible=useMemo(()=>all.filter(b=>b.date>=start && b.date<=end),[all,start,end]);
  const groups=useMemo(()=>{
    const buckets=new Map<string,typeof visible>();
    for(const b of visible){
      const date=mode!=='boxplot'?b.date:week?b.date.slice(0,4):b.date.slice(0,7);
      if(!buckets.has(date))buckets.set(date,[]);
      buckets.get(date)!.push(b);
    }
    return Array.from(buckets,([label,list])=>{
      const values=list.map(b=>b.close).sort((a,b)=>a-b);
      return {label,list,box:[0,.25,.5,.75,1].map(p=>quantile(values,p))};
    });
  },[visible,mode,week]);
  const invalid=visible.some(b=>!b.ohlc.every(x=>Number.isFinite(x)&&x>0) || b.ohlc[2]>Math.min(b.ohlc[0],b.close)||b.ohlc[3]<Math.max(b.ohlc[0],b.close));
  const [resetKey,setResetKey]=useState(0);
  function reset(){setZoom([0,100]);setResetKey(x=>x+1)}
  const index=(n:number)=>Math.round((groups.length-1)*n/100);
  const subset=groups.slice(index(zoom[0]),index(zoom[1])+1).flatMap(g=>g.list);
  const a=subset[0],z=subset[subset.length-1];
  const delta=a&&z&&subset.length>1 ? z.close/a.close-1 : null;
  const opt=useMemo<EChartsOption>(()=>{
    const candle=mode==='candlestick'&&!invalid;
    return {
      animation:false,
      tooltip:{...baseTooltip(),renderMode:'richText',axisPointer:{type:'cross'},confine:true},
      grid:{top:22,left:8,right:24,bottom:65,containLabel:true},
      xAxis:{type:'category',data:groups.map(g=>g.label),axisLabel:{color:C.text,hideOverlap:true}},
      yAxis:{type:'value',scale:true,axisLabel:{color:C.text},splitLine:{lineStyle:{color:C.grid}}},
      dataZoom:[{type:'inside',start:zoom[0],end:zoom[1],xAxisIndex:0,filterMode:'filter',zoomOnMouseWheel:true,moveOnMouseMove:true},
        {type:'slider',bottom:6,height:28,xAxisIndex:0,borderColor:C.grid,fillerColor:'rgba(79,156,249,.22)',textStyle:{color:C.text}}],
      series: mode==='boxplot' ? [{type:'boxplot',name:'收盘价分布',data:groups.map(g=>g.box),itemStyle:{color:'#273f66',borderColor:'#75b4ff'}}]
      : candle ? [{type:'candlestick',name:week?'周线':'日线',data:visible.map(b=>b.ohlc),
          itemStyle:{color:C.up,color0:C.down,borderColor:C.up,borderColor0:C.down}}]
      : [{type:'line',name:unit?'收盘价':'收盘指数',data:visible.map(b=>b.close),showSymbol:visible.length<20,lineStyle:{width:2,color:C.portfolio},areaStyle:{color:'#4f9cf91a'}}]
    };
  },[groups,visible,mode,invalid,week,unit,resetKey]);
  if(!daily.length&&!weekly?.length)return <p className="notice">暂未取得历史数据，可刷新行情。</p>;
  return <div className="research-chart">
    <div className="row wrap">
      {!!weekly?.length && [false,true].map(v=><button key={String(v)} className={'btn sm '+(week===v?'primary':'')} onClick={()=>{setWeek(v);setPeriod(v?0:90);setFrom('');setTo('');reset()}}>{v?'周线':'日线'}</button>)}
      {modes.map(([v,label])=><button key={v} className={'btn sm '+(mode===v?'primary':'')} onClick={()=>{setMode(v);reset()}}>{label}</button>)}
      <span style={{flex:1}}/>
      {(week?[90,180,365,730,0]:[7,30,90,180,365,0]).map(n=>
        <button className={'btn sm '+(period===n&&!from&&!to?'primary':'')} key={n} onClick={()=>{setPeriod(n);setFrom('');setTo('');reset()}}>{n===0?'全部':n>=365?n/365+'年':n+'日'}</button>)}
    </div>
    <div className="row wrap small" style={{margin:'12px 0'}}>
      <input className="input" type="date" aria-label="开始日期" min={first} max={end} value={start<first?first:start} onChange={e=>{setFrom(e.target.value);reset()}}/>
      至 <input className="input" type="date" aria-label="结束日期" min={start} max={last} value={end} onChange={e=>{setTo(e.target.value);reset()}}/>
      <button className="btn sm" onClick={reset}>重置缩放</button>
      <span className="muted">可用历史 {first} 至 {last} · {all.length} 根{week?'周':'日'}线</span>
    </div>
    {visible.length ? <>
      <div className="row wrap small" style={{gap:16}}>
        <span>{a?.date} — {z?.date} · {subset.length} 根</span>
        <strong className={trendClass(delta)}>{fmtSignedPct(delta)}</strong>
        {z && <span>末值 {unit}{z.close.toFixed(2)}</span>}
        {!!subset.length && <span>收盘范围 {unit}{Math.min(...subset.map(b=>b.close)).toFixed(2)} ～ {unit}{Math.max(...subset.map(b=>b.close)).toFixed(2)}</span>}
      </div>
      <Chart option={opt} height={335} ariaLabel="历史行情，滚轮缩放，拖动平移" onZoom={(l,r)=>setZoom([l,r])}/>
      <div className="muted small">滚轮或双指缩放，拖动图面平移，底部滑块框选。{mode==='boxplot' ? (week?'按年统计周收盘值':'按月统计日收盘值')+'，箱体为 25% 至 75% 分位，须线为最小和最大值。':'最后一根可能仍在更新。'}{invalid&&mode==='candlestick'?' 部分开高低数据缺失，改用收盘走势。':''}{start<first?' 所选范围超出已取历史，按实有数据展示。':''}</div>
    </>:<p className="notice warn">所选日期没有数据，请调整范围。</p>}
  </div>;
}
