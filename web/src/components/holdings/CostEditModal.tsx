import { ItemLabel } from '../common/ItemLabel';
import { useState } from 'react';
import { apiPut, errorMessage } from '../../api/client';
import { Modal, useToast } from '../common/Ui';
import { centsToYuan } from '../../lib/format';
import { DATE_RE, PRICE_RE } from './labels';

export interface CostEditTarget {
  item_id: string;
  market_hash_name: string;
  acquired_price_cents: number | null;
  acquired_date: string | null;
}

export function CostEditModal({
  item,
  onClose,
  onSaved,
}: {
  item: CostEditTarget;
  onClose: () => void;
  onSaved: () => void;
}) {
  const toast = useToast();
  const [price, setPrice] = useState(centsToYuan(item.acquired_price_cents));
  const [date, setDate] = useState(item.acquired_date ?? '');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    const priceTrim = price.trim();
    const dateTrim = date.trim();
    if (priceTrim && !PRICE_RE.test(priceTrim)) {
      setErr('成本须为元，最多两位小数；留空表示成本未知');
      return;
    }
    if (dateTrim && !DATE_RE.test(dateTrim)) {
      setErr('成本日期须为 YYYY-MM-DD，或留空');
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      await apiPut(`/inventory/items/${encodeURIComponent(item.item_id)}/cost`, {
        acquired_price_cny: priceTrim === '' ? null : priceTrim,
        acquired_date: dateTrim === '' ? null : dateTrim,
      });
      toast('已更新成本与日期（跟踪基准价未改动）', 'ok');
      onSaved();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="编辑成本" onClose={onClose}>
      <div className="muted small" style={{ marginBottom: 10 }}>
        <ItemLabel name={item.market_hash_name} />
      </div>
      <div className="field" style={{ marginBottom: 10 }}>
        <label htmlFor="cost-price">成本（元，可清空）</label>
        <input
          id="cost-price"
          className="input"
          inputMode="decimal"
          placeholder="未知"
          value={price}
          onChange={(e) => setPrice(e.target.value)}
        />
      </div>
      <div className="field" style={{ marginBottom: 10 }}>
        <label htmlFor="cost-date">成本日期（YYYY-MM-DD，可空）</label>
        <input
          id="cost-date"
          className="input"
          placeholder="YYYY-MM-DD"
          value={date}
          onChange={(e) => setDate(e.target.value)}
        />
      </div>
      <div className="muted small" style={{ marginBottom: 10 }}>
        仅修改成本/日期，不会覆盖跟踪基准价。
      </div>
      {err ? <div className="notice err" style={{ marginBottom: 10 }}>{err}</div> : null}
      <div className="row wrap">
        <button className="btn primary" disabled={busy} onClick={() => void save()}>
          {busy ? '保存中…' : '保存'}
        </button>
        <button className="btn ghost" disabled={busy} onClick={onClose}>
          取消
        </button>
      </div>
    </Modal>
  );
}
