import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import { apiGet } from '../../api/client';

type Catalog = Record<string, {zh:string; image?:string; color?:string}>;
const Items = createContext<Catalog>({});
export const useItems = () => useContext(Items);

export function ItemProvider({children}:{children:ReactNode}) {
  const [items, setItems] = useState<Catalog>({});
  const path = useLocation().pathname;
  useEffect(() => {
    const ctrl = new AbortController();
    void apiGet<Catalog>('/item-display').then(next => {
      if (!ctrl.signal.aborted) setItems(next);
    }).catch(() => {});
    return () => ctrl.abort();
  }, [path]);
  return <Items.Provider value={items}>{children}</Items.Provider>;
}

export function ItemLabel({name, detail, compact, sub}:{name:string;detail?:boolean;compact?:boolean;sub?:string}) {
  const info = useItems()[name];
  const [failed, setFailed] = useState('');
  const image = info?.image;
  const valid = image && /^(?:\/api\/item-images\/[a-f0-9]{64}|https:\/\/community\.fastly\.steamstatic\.com\/economy\/image\/[\w-]+\/360fx270f)$/.test(image);
  const color = info?.color && /^#[0-9a-f]{6}$/i.test(info.color) ? info.color : '#627186';
  return <span className={'item-label'+(detail?' detail':compact?' compact':'')} title={name}>
    {valid && failed!==image && <span className="item-icon" style={{borderLeftColor:color,backgroundImage:'linear-gradient(120deg,'+color+'30,transparent)'}}>
      <img src={image} alt="" referrerPolicy="no-referrer" loading={detail?'eager':'lazy'} decoding="async" onError={()=>setFailed(image)} />
    </span>}
    <span className="item-caption">{info?.zh || name}
      {detail && info?.zh && <small>{name}</small>}
      {sub && <small>{sub}</small>}
    </span>
  </span>;
}
