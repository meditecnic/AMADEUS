import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { Tip } from './Tip';
import { openExternal } from './shell';
import { DEEPSEEK_SENDS, KEYLESS_SENDS, hasAllowance, routeLookup } from './stage2/searchPool';
import type { SearchPool, SearchPoolChange, SearchService, SearchServiceId } from './stage2/types';
import './searchPool.css';

/*
 * 02 连接 · 联网搜索: the services she looks things up with, in the order
 * she tries them. Read top to bottom it is the whole route of a lookup — each service while its free allowance lasts,
 * then the model's own search if you let it charge, then none — and the row that will take the next lookup is marked
 * as the connection in use is above it. Drag a row by its grip (or arrow keys on the grip) to change the order.
 */

export interface SearchPoolPreview {
  pool: SearchPool;
  update: (change: SearchPoolChange) => Promise<boolean>;
}

const count = (n: number) => n.toLocaleString('en-US');

function renewal(service: SearchService) {
  const at = new Date(service.spent_until || service.renews_at);
  if (Number.isNaN(at.getTime())) return { short: '', long: '' };
  if (service.period === 'day') {
    const hm = `${at.getHours()}:${String(at.getMinutes()).padStart(2, '0')}`;
    return { short: hm, long: `每天 ${hm} 重置` };
  }
  return { short: `${at.getMonth() + 1}/${at.getDate()}`, long: `${at.getMonth() + 1} 月 ${at.getDate()} 日重置` };
}

type Drag = { id: SearchServiceId; from: number; to: number; startY: number; dy: number; h: number };

export function SearchPoolGroup({ pool, update, relocating }: SearchPoolPreview & { relocating?: boolean }) {
  const [order, setOrder] = useState(pool.order);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [editing, setEditing] = useState<SearchServiceId | null>(null);
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ bad?: boolean; text: string } | null>(null);
  const [said, setSaid] = useState('');
  const whyId = useId();
  const deepseekId = useId();
  const noSourceId = useId();
  const rows = useRef(new Map<SearchServiceId, HTMLLIElement>());
  const grips = useRef(new Map<SearchServiceId, HTMLButtonElement>());
  const refocus = useRef<SearchServiceId | null>(null);

  useEffect(() => { if (!drag) setOrder(pool.order); }, [pool.order, drag]);
  useLayoutEffect(() => {
    if (refocus.current) grips.current.get(refocus.current)?.focus({ preventScroll: true });
    refocus.current = null;
  });

  const route = routeLookup({ ...pool, order });
  const nextId = route.kind === 'service' ? route.service.id : route.kind === 'keyless' ? 'tavily' : null;
  const keyless = route.kind === 'keyless';
  const noSource = pool.enabled && route.kind === 'none';
  const locked = busy || Boolean(relocating);

  const run = async (change: SearchPoolChange, done?: string) => {
    setBusy(true);
    setNote(null);
    const ok = await update(change).catch(() => false);
    setBusy(false);
    setNote(ok ? (done ? { text: done } : null) : { bad: true, text: '没有成功，稍后再试。' });
    return ok;
  };

  const commit = (next: SearchServiceId[], moved: SearchServiceId) => {
    const was = order;
    setOrder(next);
    setSaid(`${pool.services[moved].label} 移到第 ${next.indexOf(moved) + 1} 位`);
    void run({ order: next }).then((ok) => { if (!ok) setOrder(was); });
  };

  const move = (id: SearchServiceId, by: number) => {
    const from = order.indexOf(id);
    const to = Math.max(0, Math.min(order.length - 1, from + by));
    if (to === from) return;
    const next = [...order];
    next.splice(from, 1);
    next.splice(to, 0, id);
    refocus.current = id;
    commit(next, id);
  };

  const onGripKey = (id: SearchServiceId) => (event: KeyboardEvent<HTMLButtonElement>) => {
    if (locked) return;
    const by = event.key === 'ArrowUp' ? -1 : event.key === 'ArrowDown' ? 1 : event.key === 'Home' ? -order.length : event.key === 'End' ? order.length : 0;
    if (!by) return;
    event.preventDefault();
    move(id, by);
  };

  const onGripDown = (id: SearchServiceId) => (event: PointerEvent<HTMLButtonElement>) => {
    if (locked || event.button !== 0) return;
    const row = rows.current.get(id);
    if (!row) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    setEditing(null);
    const from = order.indexOf(id);
    setDrag({ id, from, to: from, startY: event.clientY, dy: 0, h: row.offsetHeight });
  };
  const onGripMove = (event: PointerEvent<HTMLButtonElement>) => {
    if (!drag) return;
    const dy = event.clientY - drag.startY;
    const to = Math.max(0, Math.min(order.length - 1, drag.from + Math.round(dy / drag.h)));
    setDrag({ ...drag, dy, to });
  };
  const onGripUp = () => {
    if (!drag) return;
    const { id, from, to } = drag;
    setDrag(null);
    if (to === from) return;
    const next = [...order];
    next.splice(from, 1);
    next.splice(to, 0, id);
    commit(next, id);
  };

  const shift = (index: number) => {
    if (!drag) return 0;
    if (index === drag.from) return drag.dy;
    if (drag.from < drag.to && index > drag.from && index <= drag.to) return -drag.h;
    if (drag.to < drag.from && index >= drag.to && index < drag.from) return drag.h;
    return 0;
  };

  const save = () => {
    const value = key.trim();
    if (!editing || !value || locked) return;
    const id = editing;
    void run({ key: { id, value } }, '密钥已保存。').then((ok) => { if (ok) { setEditing(null); setKey(''); } });
  };

  return (
    <section className={`ws2-m-sec ws2-sp${pool.enabled ? '' : ' is-off'}${drag ? ' is-sorting' : ''}`} aria-labelledby="ws2-cx-search">
      <div className="ws2-m-group" id="ws2-cx-search">
        联网搜索
        <span className="aside">
          <button type="button" className={`ws2-led${pool.enabled && !noSource ? ' on' : ''}`} aria-pressed={pool.enabled} aria-label="联网搜索"
            aria-describedby={noSource ? noSourceId : undefined}
            disabled={locked} onClick={() => { void run({ enabled: !pool.enabled }); }}><i />{noSource ? '还不能用' : '开启'}</button>
        </span>
      </div>

      <ol className="ws2-sp-list" aria-label="搜索服务（按顺序使用）">
        {order.map((id, index) => {
          const service = pool.services[id];
          const spent = service.configured && !hasAllowance(service);
          const left = Math.max(0, service.quota - service.used);
          const renew = renewal(service);
          const next = pool.enabled && id === nextId;
          const isKeyless = keyless && id === 'tavily';
          const dragged = drag?.id === id;
          return (
            <li
              key={id}
              ref={(el) => { if (el) rows.current.set(id, el); else rows.current.delete(id); }}
              aria-current={next ? 'true' : undefined}
              className={`ws2-sp-row${next ? ' is-next' : ''}${spent ? ' is-spent' : ''}${service.configured ? '' : ' is-bare'}${dragged ? ' is-dragged' : ''}`}
              style={{ transform: shift(index) ? `translateY(${shift(index)}px)` : undefined }}
            >
              <button
                type="button" className="ws2-sp-grip" aria-label={`调整顺序：${service.label}，第 ${index + 1} 位`}
                ref={(el) => { if (el) grips.current.set(id, el); else grips.current.delete(id); }}
                disabled={Boolean(relocating)}
                onKeyDown={onGripKey(id)} onPointerDown={onGripDown(id)} onPointerMove={onGripMove} onPointerUp={onGripUp} onPointerCancel={onGripUp}
              >
                <svg viewBox="0 0 8 14" aria-hidden="true"><circle cx="2" cy="2" r="1" /><circle cx="6" cy="2" r="1" /><circle cx="2" cy="7" r="1" /><circle cx="6" cy="7" r="1" /><circle cx="2" cy="12" r="1" /><circle cx="6" cy="12" r="1" /></svg>
              </button>
              {next ? (
                <Tip label="下次先用它"><span className="ws2-sp-no" tabIndex={-1}>{String(index + 1).padStart(2, '0')}</span></Tip>
              ) : <span className="ws2-sp-no">{String(index + 1).padStart(2, '0')}</span>}
              <span className="ws2-sp-name">
                <b>{service.label}</b>
              </span>
              <span
                className="ws2-sp-meter" role="meter" aria-label={`${service.label} ${service.period === 'day' ? '今天' : '本月'}剩余免费次数`}
                aria-valuemin={0} aria-valuemax={service.quota} aria-valuenow={service.configured ? left : 0}
                aria-valuetext={service.configured ? `剩 ${count(left)} 次，共 ${count(service.quota)} 次` : '没有密钥'}
              >
                <i style={{ ['--left' as string]: service.configured ? left / Math.max(1, service.quota) : 0 }} />
              </span>
              <Tip label={service.configured ? `${service.period === 'day' ? '今天' : '本月'}还剩 ${count(left)} 次 · ${renew.long}` : isKeyless ? 'Tavily 免密钥模式，有频率限制' : '填上密钥才会用它'}>
                <span className="ws2-sp-count" tabIndex={-1}>
                  {service.configured
                    ? <b>{spent ? '用完' : count(left)}</b>
                    : <b className="dim">{isKeyless ? '免密钥' : '—'}</b>}
                  {service.configured ? <small>↻ {renew.short}</small> : null}
                </span>
              </Tip>
              <span className="ws2-sp-act">
                {service.configured
                  ? <button type="button" className="ws2-m-link" disabled={locked} aria-expanded={editing === id}
                    onClick={() => { setEditing(editing === id ? null : id); setKey(''); setNote(null); }}>密钥</button>
                  : <button type="button" className="ws2-m-btn ws2-sp-fill" disabled={locked} aria-expanded={editing === id}
                    onClick={() => { setEditing(editing === id ? null : id); setKey(''); setNote(null); }}>填写密钥</button>}
              </span>
              {editing === id ? (
                <form className="ws2-sp-key" onSubmit={(event) => { event.preventDefault(); save(); }}>
                  <input type="password" className="ws2-cx-field" value={key} autoFocus autoComplete="new-password" spellCheck={false}
                    placeholder={`粘贴 ${service.label} 密钥`} aria-label={`${service.label} 密钥`}
                    onChange={(event) => setKey(event.target.value)}
                    onKeyDown={(event) => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setEditing(null); } }} />
                  {service.docs_url ? <button type="button" className="ws2-m-link" onClick={() => { void openExternal(service.docs_url!).catch(() => undefined); }}>去获取 ↗</button> : null}
                  {service.configured ? (
                    <button type="button" className="ws2-m-link is-danger" disabled={locked}
                      onClick={() => { void run({ key: { id, value: null } }, '密钥已清除。').then((ok) => { if (ok) setEditing(null); }); }}>清除</button>
                  ) : null}
                  <button type="submit" className="ws2-m-btn" disabled={locked || !key.trim()}>{busy ? '保存中…' : '保存'}</button>
                </form>
              ) : null}
            </li>
          );
        })}
      </ol>

      <div className="ws2-sp-chain">
        {/* Off until you turn it on, and it says beside the switch where the search words go. */}
        <div className={`ws2-sp-link is-keyless${pool.enabled && keyless ? ' is-next' : ''}${pool.keyless_fallback ? '' : ' is-skipped'}`}
          aria-current={pool.enabled && keyless ? 'true' : undefined}>
          <i className="node" aria-hidden="true" />
          <span className="what">
            <b>Tavily 免密钥</b>
            <Tip label="一个密钥都没填时才用；有频率限制"><span className="ws2-sp-tag" tabIndex={-1}>限频</span></Tip>
          </span>
          <button type="button" className={`ws2-led${pool.keyless_fallback ? ' on' : ''}`} aria-pressed={pool.keyless_fallback}
            aria-label="没有密钥时用 Tavily 免密钥搜索" aria-describedby={whyId} disabled={locked || !pool.enabled}
            onClick={() => { void run({ keyless_fallback: !pool.keyless_fallback }); }}><i />开启</button>
          <p className="ws2-sp-why" id={whyId}>{KEYLESS_SENDS}</p>
        </div>
        {pool.deepseek_fallback !== undefined ? (
          <div className={`ws2-sp-link is-paid${pool.enabled && route.kind === 'deepseek' ? ' is-next' : ''}${pool.deepseek_fallback ? '' : ' is-skipped'}`}
            aria-current={pool.enabled && route.kind === 'deepseek' ? 'true' : undefined}>
            <i className="node" aria-hidden="true" />
            <span className="what">
              <b>DeepSeek 搜索</b>
              <Tip label="免费额度都用完后才会用；每次查询由 DeepSeek 计费"><span className="ws2-sp-cost" tabIndex={-1}>按次计费</span></Tip>
            </span>
            <button type="button" className={`ws2-led${pool.deepseek_fallback ? ' on' : ''}`} aria-pressed={pool.deepseek_fallback}
              aria-label="免费额度用完后用 DeepSeek 搜索（按次计费）" aria-describedby={deepseekId} disabled={locked || !pool.enabled}
              onClick={() => { void run({ deepseek_fallback: !pool.deepseek_fallback }); }}><i />开启</button>
            <p className="ws2-sp-why" id={deepseekId}>{DEEPSEEK_SENDS}</p>
          </div>
        ) : null}
        {pool.paid_open !== false ? (
          <div className={`ws2-sp-link is-paid${pool.enabled && route.kind === 'paid' ? ' is-next' : ''}${pool.paid_fallback ? '' : ' is-skipped'}`}
            aria-current={pool.enabled && route.kind === 'paid' ? 'true' : undefined}>
            <i className="node" aria-hidden="true" />
            <span className="what">
              <b>模型自带搜索</b>
              <Tip label="免费额度都用完后才会用；每次查询由模型服务商计费"><span className="ws2-sp-cost" tabIndex={-1}>按次计费</span></Tip>
            </span>
            <button type="button" className={`ws2-led${pool.paid_fallback ? ' on' : ''}`} aria-pressed={pool.paid_fallback}
              aria-label="免费额度用完后用模型自带搜索（按次计费）" disabled={locked || !pool.enabled}
              onClick={() => { void run({ paid_fallback: !pool.paid_fallback }); }}><i />开启</button>
          </div>
        ) : null}
        <div className={`ws2-sp-link is-end${route.kind === 'none' ? ' is-next' : ''}`} aria-current={route.kind === 'none' ? 'true' : undefined}>
          <i className="node" aria-hidden="true" />
          <span className="what"><b>不联网</b></span>
          {noSource ? <p className="ws2-sp-why" id={noSourceId}>现在没有能用的搜索服务。填一个密钥，或打开上面的一项。</p> : null}
        </div>
      </div>

      {note ? <p className={`ws2-m-note${note.bad ? ' is-bad' : ''}`} role={note.bad ? 'alert' : 'status'}>{note.text}</p> : null}
      <p className="ws2-vh" role="status" aria-live="polite">{said}</p>
    </section>
  );
}
