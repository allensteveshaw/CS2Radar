import { useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import type { Bootstrap } from '../App';
import SteamImport from '../components/holdings/SteamImport';
import { apiPatch, apiPost, errorMessage } from '../api/client';
import { fmtTime } from '../lib/format';
import './start.css';

type Props = { boot: Bootstrap; refresh:()=>Promise<void>; switching:boolean; toggleDemo:()=>void };
const steps = [
  {id:'inventory',name:'导入库存',detail:'Steam 主页或本机文件'},
  {id:'market',name:'连接行情',detail:'获取价格和市场走势'},
  {id:'ai',name:'AI 解读',detail:'可选，按量付费'},
] as const;
type Step = typeof steps[number]['id'];

async function guide(action:'steamdt'|'ai'|'dismiss'){
  const r=await fetch('/api/guide/'+action,{method:'POST',headers:{'X-CS2Radar':'guide'}});
  if(!r.ok)throw new Error('没能打开操作，请从桌面控制台继续，或刷新页面重试。');
}

function Welcome({boot,start,skip,switching,toggleDemo}: Props & {start:(s:Step)=>void;skip:()=>void}){
  return <>
    <section className="g-hero">
      <div>
        <span className="g-eyebrow">欢迎使用 CS2Radar</span>
        <h1>你的饰品，今天涨了吗？</h1>
        <p>看看仓库值多少钱，比较各平台的求购价，再和大盘比一比。第一次来，建议先逛逛模拟仓库。</p>
        <div className="g-actions">
          <button className="btn primary" disabled={switching} onClick={toggleDemo}>{switching?'正在打开…':'先看演示 →'}</button>
          <button className="btn" onClick={()=>start('inventory')}>导入我的库存</button>
        </div>
        <small>演示无需登录或密钥，退出后不会混入个人仓库。</small>
      </div>
      <div className="g-preview" aria-label="模拟的仓库走势图">
        <div className="g-between"><span>仓库市值</span><span className="g-chip">模拟示例</span></div>
        <strong>¥ 3,268.80</strong><span> + 5.12%</span>
        <svg viewBox="0 0 330 106" aria-hidden="true">
          <defs><linearGradient id="g-fill" x2="0" y2="1"><stop stopColor="#4ee5bb" stopOpacity=".3"/><stop offset="1" stopColor="#4ee5bb" stopOpacity="0"/></linearGradient></defs>
          <path stroke="#23394a" d="M0 20H330M0 52H330M0 84H330"/>
          <path stroke="#7097bd" strokeDasharray="4 4" fill="none" d="M0 84L35 69L58 74L84 68L106 72L132 56L150 65L186 53L212 64L245 49L268 58L306 38L325 43"/>
          <path fill="url(#g-fill)" d="M0 84L27 67L47 73L78 43L102 58L133 49L152 61L184 47L214 21L236 35L263 29L279 37L310 15L324 10V106H0Z"/>
          <path stroke="#54e5c2" strokeWidth="2.8" fill="none" d="M0 84L27 67L47 73L78 43L102 58L133 49L152 61L184 47L214 21L236 35L263 29L279 37L310 15L324 10"/>
          <circle cx="324" cy="10" r="4" fill="#54e5c2"/>
        </svg>
        <div className="g-between"><span>● 仓库　 <span className="g-muted">┄ 大盘</span></span><span>近 7 日</span></div>
      </div>
    </section>
    <div className="g-between g-heading"><h2>按你的需要开始</h2><button className="g-link" onClick={skip}>跳过引导，进入总览 →</button></div>
    <div className="g-options">{steps.map((s,i)=>
      <button key={s.id} onClick={()=>start(s.id)}>
        <span className="g-between"><b>0{i+1}</b><span>↗</span></span>
        <strong>{s.name}</strong>
        <span>{['只想登记持仓？不用开通任何 API，导入前先核对清单。','只看大盘也可以。用自己的 SteamDT 密钥查看价格和走势。','希望了解判断理由？先体验免费规则，需要时再启用付费解读。'][i]}</span>
      </button>)}</div>
    <p className="g-foot">库存默认保存在本机。{boot.guide.catalog>0?'已载入 '+boot.guide.catalog.toLocaleString('zh-CN')+' 款饰品的中英文目录。':''}随时点击右上角「新手引导」回来。</p>
  </>;
}

export default function StartPage(props:Props){
  const {boot:b,refresh,toggleDemo,switching}=props;
  const [params]=useSearchParams();
  const navigate=useNavigate();
  const [busy,setBusy]=useState(false);
  const [note,setNote]=useState('');
  const [err,setErr]=useState('');
  const [reviewed,setReviewed]=useState(false);
  const selected=steps.find(s=>s.id===params.get('step'))?.id;
  const current=selected??(b.inventory.count?'market':null);
  const market=b.steamdt, ai=b.ai, desktop=b.guide.desktop;
  const connected=market.configured&&!market.auth_disabled&&!!market.last_success_at;
  const aiOn=ai.configured&&ai.enabled&&!ai.paused;
  useEffect(()=>{
    if((current==='market'&&market.configured)||(current==='ai'&&ai.configured))setNote('');
  },[market.configured,ai.configured,current,market.last_success_at]);
  const status=[b.inventory.count?b.inventory.total_quantity+' 件已导入':'待导入',
    !market.configured?'未连接':market.auth_disabled?'请核对密钥':connected?'已连通':'等待行情',
    aiOn?'已启用':ai.paused?'已暂停':ai.configured?'已保存':'可跳过'];
  useEffect(()=>{
    if(b.demo||!current)return;
    const id=window.setInterval(()=>{if(!document.hidden)void refresh()},4000);
    const focus=()=>void refresh();
    window.addEventListener('focus',focus);
    return ()=>{window.clearInterval(id); window.removeEventListener('focus',focus)};
  },[current,b.demo,refresh]);
  useEffect(()=>{setErr('');setNote('');setReviewed(false);window.scrollTo(0,0)},[current]);
  const go=(step:Step)=>navigate('/start?step='+step);
  async function act(fn:()=>Promise<void>){
    if(busy)return;
    setBusy(true);setErr('');setNote('');
    try{await fn();await refresh()}catch(e){setErr(errorMessage(e))}finally{setBusy(false)}
  }
  const finish=()=>void act(async()=>{await guide('dismiss');window.location.assign('/')});
  const open=(key:'steamdt'|'ai')=>void act(async()=>{
    await guide(key);
    setNote('请切到 CS2Radar 桌面窗口填写密钥。保存后回到这里，状态会自动更新。');
  });
  if(b.demo)return <div className="guide"><section className="g-body">
    <span className="g-eyebrow">演示仓库</span><h1>准备好看自己的饰品了吗？</h1>
    <p>演示里的价格和持仓都是模拟的。退出后会回到你的本机仓库，之前保存的库存和成本不受影响。</p>
    <div className="g-actions"><button className="btn primary" disabled={switching} onClick={toggleDemo}>退出演示，开始设置</button><Link to="/" className="btn">继续体验</Link></div>
  </section></div>;
  if(!current)return <div className="guide">{err&&<p className="notice err">{err}</p>}<Welcome {...props} start={go} skip={finish}/></div>;
  return <div className="guide">
    <div className="g-between g-heading"><h1>设置我的看板</h1><button className="g-link" onClick={finish}>稍后再配，进入总览 →</button></div>
    <div className="g-flow">
      <aside>{steps.map((s,i)=><button key={s.id} onClick={()=>go(s.id)} aria-current={current===s.id?'step':undefined}>
        <span className="g-between"><strong>{i+1}　{s.name}</strong><span className="g-chip">{status[i]}</span></span>
        <span>{s.detail}</span>
      </button>)}
        <p>每一步都可以单独设置。退出后，从顶部「新手引导」继续。</p>
      </aside>
      <section className="g-body">
        {current==='inventory'&&<>
          <span className="g-eyebrow">01　/　库存</span>
          <h2>{b.inventory.count?'已保存 '+b.inventory.total_quantity+' 件饰品':'把 Steam 库存带进来'}</h2>
          <p>先预览，核对数量和移出项后再确认。导入不会更改你的 Steam 仓库，也不会发起交易。</p>
          <SteamImport onImported={()=>void refresh()}/>
          {!b.inventory.count&&<p className="g-muted">不方便公开库存？也可以 <Link to="/import">使用 CSV 表格</Link> 或 <Link to="/holdings">手动添加</Link>。</p>}
        </>}
        {current==='market'&&<>
          <span className="g-eyebrow">02　/　行情</span>
          <h2>{connected?'行情已经连通':'让看板显示真实价格'}</h2>
          <p>Steam 告诉我们你有哪些饰品，SteamDT 提供价格。只记录库存可以跳过，想看大盘则只需这一步。</p>
          <ol>
            <li><a target="_blank" rel="noreferrer" href="https://steamdt.com/">打开 SteamDT ↗</a>，登录后进入「个人中心 → API 管理」。</li>
            <li>按照页面说明申请 API Key，复制完整密钥。<a href="https://doc.steamdt.com/" target="_blank" rel="noreferrer">查看官方说明 ↗</a></li>
            <li>{desktop?'点下方按钮，在弹出的本机窗口粘贴密钥，点击「保存并应用」。回到这里等状态更新，不用重启。':'在系统用户环境变量中添加 STEAMDT_API_KEY，填入密钥后重新打开终端并启动服务。'}</li>
          </ol>
          <div className="g-status" role="status">
            <b>{!market.configured?'尚未填写行情密钥':market.auth_disabled?'密钥未通过验证，已暂停更新':connected?'✓ 已收到 SteamDT 数据':'密钥已保存，等待首次响应'}</b>
            <div>{!market.configured?'无需提供 Steam 密码或交易链接。':market.auth_disabled?'请从 SteamDT 重新复制有效密钥，注意不要粘贴 AI 密钥。':
              market.error_kind==='quota'?'本次请求达到额度上限。软件会等待额度恢复，请勿反复刷新。':
              market.error_kind?'本次同步未完成，请检查网络。软件会保留已有数据。':
              connected?'最近成功时间 '+fmtTime(market.last_success_at)+'。库存报价会分批到达。':'正在尝试连接。首次同步可能需要几分钟，可先完成设置。'}</div>
          </div>
          <div className="g-actions">
            {desktop&&<button className="btn primary" disabled={busy} onClick={()=>open('steamdt')}>{market.configured?'更换行情密钥':'填写行情密钥'}</button>}
            {connected&&<button className="btn" disabled={busy} onClick={()=>void act(async()=>{await guide('dismiss');window.location.assign('/market')})}>完成，查看大盘 →</button>}
            {!connected&&market.configured&&!market.auth_disabled&&!market.error_kind&&<button disabled={busy} className="btn" onClick={()=>void act(async()=>{await apiPost('/sync/refresh',{scope:'market'});setNote('已请求更新，稍后自动显示结果。')})}>请求行情更新</button>}
          </div>
        </>}
        {current==='ai'&&<>
          <span className="g-eyebrow">03　/　可选功能</span><h2>需要 AI 帮你读行情吗？</h2>
          <p>不配置也有本地规则判断。AI 会解释支持和反对的理由，不能代替你的判断，也不会下单。</p>
          <ol>
            <li>选择一个服务。<a href="https://help.aliyun.com/zh/model-studio/get-api-key" target="_blank" rel="noreferrer">百炼北京通用按量密钥 ↗</a> 对应 1214，<a href="https://platform.deepseek.com/api_keys" target="_blank" rel="noreferrer">DeepSeek 官方密钥 ↗</a> 对应 Flash。套餐专用密钥不可用于直连。</li>
            <li>{desktop?'在本机窗口选择相同的服务，粘贴密钥后保存。':'在项目目录运行 scripts/setup-deepseek.bat，选择服务并保存。'}</li>
            <li>启用后，进入「查饰品」选中皮肤，等报价和日线齐全，再点「DeepSeek 分析一次」。</li>
          </ol>
          <div className="g-status"><b>{aiOn?'✓ 已启用手动解读':ai.configured?'已保存密钥，尚未启用':'默认关闭 · 可以跳过'}</b>
            <div>{ai.configured&&<>当前模型 {ai.model}。首次手动调用时验证密钥。<br/></>}仅在手动请求时发送分析摘要。服务商按用量计费，每日最多 20 次，含 1 次手动日报预留。</div>
          </div>
          {desktop&&<button className="btn" disabled={busy} onClick={()=>open('ai')}>{ai.configured?'更换 AI 密钥':'填写 AI 密钥'}</button>}
          {ai.configured&&!aiOn&&<>
            <label className="g-check"><input type="checkbox" checked={reviewed} onChange={e=>setReviewed(e.target.checked)}/>我了解手动请求会发送摘要，并可能产生费用</label>
            <button className="btn primary" disabled={!reviewed||busy} onClick={()=>void act(async()=>{await apiPatch('/settings',{ai:{enabled:true,paused:false}})})}>启用手动解读</button>
          </>}
          {aiOn&&<p><Link to="/research">查一件饰品 →</Link>　<Link to="/settings">管理用量与暂停</Link></p>}
        </>}
        {note&&<p className="notice info" role="status">{note}</p>}
        {err&&<p className="notice err" role="alert">{err}</p>}
        <footer className="g-between">
          {current==='inventory'?<Link to="/">返回首页</Link>:<button className="g-link" onClick={()=>go(current==='ai'?'market':'inventory')}>← 上一步</button>}
          {current==='ai'?<button className="btn primary" disabled={busy} onClick={finish}>{aiOn?'完成，打开看板':'暂不启用，打开看板'}</button>:
            <button className="btn" onClick={()=>go(current==='inventory'?'market':'ai')}>{current==='inventory'?(b.inventory.count?'下一步，连接行情 →':'跳过库存，先看行情 →'):connected?'下一步，了解 AI →':'暂时跳过行情 →'}</button>}
        </footer>
      </section>
    </div>
  </div>;
}
