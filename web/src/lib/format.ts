// 金额：整数分。所有金额显示均为人民币；未知显示「—」。
export function fmtMoney(cents: number | null | undefined, opts: { sign?: boolean } = {}): string {
  if (cents === null || cents === undefined || Number.isNaN(cents)) return '—';
  const neg = cents < 0;
  const abs = Math.abs(cents);
  const yuan = Math.floor(abs / 100);
  const fen = abs % 100;
  const yuanStr = yuan.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  const body = `${neg ? '-' : opts.sign && cents > 0 ? '+' : ''}¥${yuanStr}.${fen.toString().padStart(2, '0')}`;
  return body;
}

export function fmtCnyYuan(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === '') return '—';
  const n = typeof v === 'number' ? v : Number(v);
  if (!Number.isFinite(n)) return '—';
  return fmtMoney(Math.round(n * 100));
}

/** 百分比：输入 0.05 表示 5%；带符号。 */
export function fmtSignedPct(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  const s = (v * 100).toFixed(digits);
  return `${v > 0 ? '+' : ''}${s}%`;
}

export function fmtPct(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return `${(v * 100).toFixed(digits)}%`;
}

export function fmtSignedMoney(cents: number | null | undefined): string {
  return fmtMoney(cents, { sign: true });
}

export function trendClass(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v) || v === 0) return 'flat';
  return v > 0 ? 'up' : 'down';
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).formatToParts(d);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? '';
  return `${get('year')}-${get('month')}-${get('day')} ${get('hour')}:${get('minute')}:${get('second')}`;
}

export function fmtShortTime(iso: string | null | undefined): string {
  const s = fmtTime(iso);
  return s === '—' ? s : s.slice(5, 16);
}

export function fmtAge(iso: string | null | undefined): string {
  if (!iso) return '—';
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return '—';
  const sec = Math.max(0, Math.floor((Date.now() - t) / 1000));
  if (sec < 60) return `${sec} 秒前`;
  if (sec < 3600) return `${Math.floor(sec / 60)} 分钟前`;
  if (sec < 86400) return `${Math.floor(sec / 3600)} 小时前`;
  return `${Math.floor(sec / 86400)} 天前`;
}

export function yuanToCents(input: string | number | null | undefined): number | null {
  if (input === null || input === undefined || input === '') return null;
  const s = String(input).trim();
  if (!/^\d+(\.\d{1,2})?$/.test(s)) return null;
  const [a, b = ''] = s.split('.');
  return parseInt(a, 10) * 100 + parseInt((b + '00').slice(0, 2), 10);
}

export function centsToYuan(cents: number | null | undefined): string {
  if (cents === null || cents === undefined) return '';
  const neg = cents < 0;
  const abs = Math.abs(cents);
  return `${neg ? '-' : ''}${Math.floor(abs / 100)}.${(abs % 100).toString().padStart(2, '0')}`;
}

export const PLATFORM_NAMES: Record<string, string> = {
  buff: 'BUFF',
  youshu: '悠悠有品',
  c5: 'C5',
  haloskins: 'HALOSKINS',
  steam: 'Steam',
};

export const DIRECTION_LABELS: Record<string, string> = {
  observe: '观察',
  hold: '持有',
  accumulate: '关注买入',
  buy: '关注买入',
  trim: '减仓关注',
  sell: '卖出关注',
  avoid_default: '回避',
};

export const SIGNAL_TYPE_LABELS: Record<string, string> = {
  low_percentile_reversal: '低位分位及企稳',
  breakout_persistence: '突破及持续性',
  relative_strength: '相对大盘强弱',
  cross_platform_spread: '跨平台价差',
};

export const RELATION_LABELS: Record<string, string> = {
  holding: '持仓',
  watchlist: '自选',
  discovered: '发现',
};

export const REASON_LABELS: Record<string, string> = {
  currency_not_cny: '币种非人民币',
  platform_not_in_scope: '平台不在估值范围',
  no_sell_price: '无在售价格',
  non_positive: '价格非正',
  stale: '报价陈旧',
  missing_time: '缺少报价时间',
  outlier: '价格异常，已排除',
  steam_stale: 'Steam 参考价陈旧',
  fee_unknown: '手续费未知，为税费前',
  depth_unknown: '求购深度未知，仅单件参考',
  no_baseline: '缺少期初基线',
  zero_denominator: '分母为零，不可算',
  insufficient_samples: '样本不足，不可算',
  flow_without_segment: '资金流与分段未对齐',
  flow_without_price: '资金流缺少价格',
  no_price: '无有效报价',
  stale_all: '全部报价陈旧',
  restricted: '锁定/不可交易/状态未知',
  steam_single_reference: 'Steam 报价单独参考',
};

export function reasonLabel(code: string): string {
  return REASON_LABELS[code] ?? code;
}
