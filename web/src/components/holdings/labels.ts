export const FRESHNESS_LABELS: Record<string, string> = {
  live: '行情有效',
  stale: '数据陈旧',
  offline: '离线或未配置',
  empty: '待导入',
  demo: '演示模式',
};

export const COVERAGE_LABELS: Record<string, string> = {
  multi: '多平台',
  single: '单一来源',
  none: '无有效报价',
};

export const EVENT_TYPE_LABELS: Record<string, string> = {
  added: '新增',
  removed: '移出',
  updated: '更新',
  cost_edited: '成本编辑',
  cost_edit: '成本编辑',
};

export function freshnessLabel(status: string | null | undefined): string {
  if (!status) return '未知';
  return FRESHNESS_LABELS[status] ?? status;
}

export function coverageLabel(coverage: string | null | undefined): string {
  if (!coverage) return '未知';
  return COVERAGE_LABELS[coverage] ?? coverage;
}

export function eventTypeLabel(eventType: string | null | undefined): string {
  if (!eventType) return '—';
  return EVENT_TYPE_LABELS[eventType] ?? eventType;
}

export function tradableLabel(tradable: boolean | null | undefined): string {
  if (tradable === true) return '可交易';
  if (tradable === false) return '不可交易';
  return '未知';
}

export function dash(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  return String(value);
}

export function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return String(Date.now());
}

export const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
export const PRICE_RE = /^\d+(\.\d{1,2})?$/;
