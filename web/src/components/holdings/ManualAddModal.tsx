import { useState } from 'react';
import { apiPost, errorMessage } from '../../api/client';
import { Modal, useToast } from '../common/Ui';
import { DATE_RE, PRICE_RE } from './labels';

const EMPTY = {
  market_hash_name: '',
  quantity: '1',
  tradable: '',
  acquired_price_cny: '',
  acquired_date: '',
  asset_id: '',
  notes: '',
};

export function ManualAddModal({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const set = (key: keyof typeof EMPTY, value: string) => setForm((s) => ({ ...s, [key]: value }));

  const save = async () => {
    const name = form.market_hash_name.trim();
    if (!name) {
      setErr('market_hash_name 必填');
      return;
    }
    if (name.length > 200) {
      setErr('市场名称不超过 200 字符');
      return;
    }
    const qty = Number(form.quantity);
    if (!Number.isInteger(qty) || qty < 1) {
      setErr('数量须为正整数');
      return;
    }
    const price = form.acquired_price_cny.trim();
    if (price && !PRICE_RE.test(price)) {
      setErr('成本须为元，最多两位小数；留空表示未知');
      return;
    }
    const date = form.acquired_date.trim();
    if (date && !DATE_RE.test(date)) {
      setErr('成本日期须为 YYYY-MM-DD，或留空');
      return;
    }
    const notes = form.notes.trim();
    if (notes.length > 200) {
      setErr('备注不超过 200 字符');
      return;
    }
    const body: Record<string, unknown> = {
      market_hash_name: name,
      quantity: qty,
    };
    if (form.tradable === 'true') body.tradable = true;
    else if (form.tradable === 'false') body.tradable = false;
    if (price) body.acquired_price_cny = price;
    if (date) body.acquired_date = date;
    const asset = form.asset_id.trim();
    if (asset) body.asset_id = asset;
    if (notes) body.notes = notes;

    setBusy(true);
    setErr(null);
    try {
      await apiPost('/inventory/items', body);
      toast('已手工添加持仓', 'ok');
      setForm(EMPTY);
      onSaved();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="手工添加持仓" onClose={onClose}>
      <div className="field" style={{ marginBottom: 8 }}>
        <label htmlFor="add-name">市场名称（必填）</label>
        <input id="add-name" className="input" value={form.market_hash_name} onChange={(e) => set('market_hash_name', e.target.value)} />
      </div>
      <div className="row wrap" style={{ marginBottom: 8 }}>
        <div className="field" style={{ flex: 1 }}>
          <label htmlFor="add-qty">数量</label>
          <input id="add-qty" className="input" inputMode="numeric" value={form.quantity} onChange={(e) => set('quantity', e.target.value)} />
        </div>
        <div className="field" style={{ flex: 1 }}>
          <label htmlFor="add-tradable">可交易</label>
          <select id="add-tradable" className="select" value={form.tradable} onChange={(e) => set('tradable', e.target.value)}>
            <option value="">未知</option>
            <option value="true">可交易</option>
            <option value="false">不可交易</option>
          </select>
        </div>
      </div>
      <div className="row wrap" style={{ marginBottom: 8 }}>
        <div className="field" style={{ flex: 1 }}>
          <label htmlFor="add-price">成本（元，可空）</label>
          <input id="add-price" className="input" inputMode="decimal" value={form.acquired_price_cny} onChange={(e) => set('acquired_price_cny', e.target.value)} />
        </div>
        <div className="field" style={{ flex: 1 }}>
          <label htmlFor="add-date">成本日期（可空）</label>
          <input id="add-date" className="input" placeholder="YYYY-MM-DD" value={form.acquired_date} onChange={(e) => set('acquired_date', e.target.value)} />
        </div>
      </div>
      <div className="field" style={{ marginBottom: 8 }}>
        <label htmlFor="add-asset">资产标识（可空，保留前导零）</label>
        <input id="add-asset" className="input mono" value={form.asset_id} onChange={(e) => set('asset_id', e.target.value)} />
      </div>
      <div className="field" style={{ marginBottom: 10 }}>
        <label htmlFor="add-notes">备注（可空）</label>
        <input id="add-notes" className="input" value={form.notes} onChange={(e) => set('notes', e.target.value)} />
      </div>
      {err ? <div className="notice err" style={{ marginBottom: 10 }}>{err}</div> : null}
      <div className="row wrap">
        <button className="btn primary" disabled={busy} onClick={() => void save()}>
          {busy ? '提交中…' : '添加'}
        </button>
        <button className="btn ghost" disabled={busy} onClick={onClose}>
          取消
        </button>
      </div>
    </Modal>
  );
}
