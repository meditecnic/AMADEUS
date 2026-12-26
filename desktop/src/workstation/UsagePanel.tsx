import { useEffect, useRef, useState } from 'react';
import { Choice } from './Choice';
import { PLAN_USAGE_URL } from './connections/chatgpt';
import { errorText } from './DataPanel';
import { usageReport, type PlanUsage, type Pricing, type UsagePurpose, type UsageReport } from './dataApi';
import { openExternal } from './shell';
import { useSystemMenuRefreshKey } from './SystemMenu';

/*
 * 06 用量: calls and tokens per model over a month, this conversation or all time, and what they would cost at the
 * catalogue's prices. An estimate, never a bill: totals stay in their own currencies, and calls a provider did not
 * report, or models without a price, are counted out loud rather than guessed. A ChatGPT plan is counted by purpose
 * and never priced.
 */

type Range = UsageReport['range'];
const PURPOSE: Partial<Record<UsagePurpose, string>> = { background: '后台', search: '搜索', fetch: '读网页', ocr: '识字', asr: '语音识别' };
const PLAN_PURPOSE: Record<PlanUsage['purpose'], string> = {
  chat: '她的话', translation: '字幕', memory: '记忆', title: '标题', diary: '手记', compression: '整理旧对话', other: '其他',
};
const CURRENCY: Record<string, string> = { CNY: '¥', USD: '$', EUR: '€' };
const money = (currency: string, amount: number) => {
  const value = amount.toFixed(amount > 0 && amount < 0.01 ? 4 : 2);
  const sign = CURRENCY[currency];
  return sign ? `${sign}${value}` : `${value} ${currency}`;
};
const spoken = (seconds: number) => {
  const tenths = Math.round(seconds * 10) / 10;
  if (tenths < 60) return `${tenths} 秒`;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)} 分 ${whole % 60} 秒`;
};
const count = (value: number | null) => value === null ? '—' : value >= 1_000_000 ? `${(value / 1_000_000).toFixed(2)}M` : value >= 10_000 ? `${(value / 1000).toFixed(1)}K` : value.toLocaleString('en-US');
const validRate = (value: unknown) => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const hasAsrRate = (pricing: Pricing | null) => Boolean(pricing && (validRate(pricing.per_second) || validRate(pricing.per_call)));

export function UsagePanel({
  conversationId,
  providerName,
  relocating = false,
}: {
  conversationId: string | null;
  providerName: (id: string) => string;
  relocating?: boolean;
}) {
  const [range, setRange] = useState<Range>('month');
  const [scopedReport, setScopedReport] = useState<{
    range: Range;
    conversationId: string | null;
    report: UsageReport;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(!relocating);
  const refreshKey = useSystemMenuRefreshKey('usage');
  const lastScopeRef = useRef<{ range: Range; conversationId: string | null } | null>(null);
  const hasCurrentReportRef = useRef(false);

  // Fall back to an available range immediately when the active conversation disappears (e.g. worldline shift).
  const activeRange: Range = range === 'conversation' && !conversationId ? 'month' : range;
  if (activeRange !== range) {
    setRange(activeRange);
  }
  const scopeConversationId = activeRange === 'conversation' ? conversationId : null;
  const report = !relocating
    && scopedReport
    && scopedReport.range === activeRange
    && scopedReport.conversationId === scopeConversationId
    ? scopedReport.report
    : null;
  hasCurrentReportRef.current = report !== null;

  useEffect(() => {
    if (relocating) {
      setScopedReport(null);
      setLoading(false);
      setError(null);
      return;
    }
    if (activeRange === 'conversation' && !scopeConversationId) {
      setLoading(false);
      return;
    }
    const scopeChanged = !lastScopeRef.current
      || lastScopeRef.current.range !== activeRange
      || lastScopeRef.current.conversationId !== scopeConversationId;
    lastScopeRef.current = { range: activeRange, conversationId: scopeConversationId };
    let live = true;
    if (scopeChanged || !hasCurrentReportRef.current) setLoading(true);
    setError(null);
    usageReport(activeRange, scopeConversationId ?? undefined).then(
      (value) => {
        if (live) {
          setScopedReport({ range: activeRange, conversationId: scopeConversationId, report: value });
          setLoading(false);
        }
      },
      (failure) => { if (live) { setError(errorText(failure, '读不到用量。')); setLoading(false); } },
    );
    return () => { live = false; };
  }, [activeRange, scopeConversationId, relocating, refreshKey]);

  const totals = report ? Object.entries(report.totals_by_currency) : [];
  const planOnly = Boolean(report && report.plan.length > 0 && report.groups.length === 0);
  const calls = report?.groups.reduce((sum, group) => sum + group.calls, 0) ?? 0;
  return (
    <div className={`ws2-usage${loading ? ' is-loading' : ''}`} aria-busy={loading || undefined}>
      <div className="ws2-m-row is-choice">
        <div className="ws2-m-label"><b>范围</b></div>
        <Choice label="用量范围" value={activeRange} onChange={setRange} disabled={relocating} options={[
          { value: 'month', label: '本月' },
          { value: 'conversation', label: '这个会话', disabled: !conversationId },
          { value: 'all', label: '全部' },
        ]} />
      </div>

      {/* The estimate, large, with its terms right under it. Someone who only uses a plan pays nothing per call. */}
      {planOnly ? null : (
        <>
          <div className="ws2-usage-sum">
            <span className="lbl">估算花费</span>
            <span className="amt">
              {report && totals.length ? totals.map(([currency, amount], index) => (
                <span key={currency}>{index ? <i className="plus">+</i> : null}{money(currency, amount)}</span>
              )) : <span className="none">{loading ? '…' : '—'}</span>}
            </span>
            <span className="calls">{report ? `${calls} 次调用` : ''}</span>
          </div>
          <p className="ws2-m-note ws2-usage-terms">按模型参考价估算，以服务商账单为准。</p>
        </>
      )}

      {relocating ? (
        <p className="ws2-m-note is-bad" role="status" data-testid="usage-relocating-note">数据已迁移至新位置，重启后才能查看用量。</p>
      ) : error ? <p className="ws2-m-note is-bad" role="alert">{error}</p> : null}
      {report && report.groups.length === 0 && !planOnly ? <p className="ws2-m-note">{activeRange === 'conversation' ? '这个会话还没有调用。' : '这段时间没有调用。'}</p> : null}
      {report && report.groups.length > 0 ? (
        <table className="ws2-usage-table">
          <thead>
            <tr><th scope="col">模型</th><th scope="col">调用</th><th scope="col">输入</th><th scope="col">输出</th><th scope="col">缓存命中</th><th scope="col">估算</th></tr>
          </thead>
          <tbody>
            {report.groups.map((group) => (
              <tr key={`${group.provider_id}/${group.model_id}/${group.purpose}/${group.billing_tier}`}>
                <th scope="row">
                  <b>{group.model_id}</b>
                  <small>
                    {providerName(group.provider_id)}
                    {PURPOSE[group.purpose] ? ` · ${PURPOSE[group.purpose]}` : ''}
                    {group.pages !== null ? ` · ${group.pages} 页` : ''}
                    {group.duration_seconds !== null ? ` · ${spoken(group.duration_seconds)}` : ''}
                  </small>
                </th>
                <td>{group.calls}</td>
                <td>{count(group.input_tokens)}</td>
                <td>{count(group.output_tokens)}</td>
                <td>{count(group.cached_tokens)}</td>
                <td className={group.estimated_cost === null ? 'na' : undefined}>
                  {group.estimated_cost === null || !group.pricing
                    ? (group.purpose === 'asr'
                      ? (hasAsrRate(group.pricing) ? '未估算' : '无价格')
                      : (group.pricing || group.purpose === 'ocr' ? '未估算' : '无价格'))
                    : money(group.pricing.currency, group.estimated_cost)}
                  {group.estimated_cost !== null && group.unestimated_calls > 0 ? <small>另 {group.unestimated_calls} 次未估算</small> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {report && (report.unreported_calls > 0 || report.unpriced_models.length > 0) ? (
        <ul className="ws2-usage-gaps">
          {report.unreported_calls > 0 ? <li>有 {report.unreported_calls} 次调用，服务商没有报告用了多少 token，没算进估算。</li> : null}
          {report.unpriced_models.length > 0 ? (
            <li>{report.unpriced_models.map((row) => row.model_id).join('、')} 在目录里没有价格，只记调用次数。</li>
          ) : null}
        </ul>
      ) : null}

      {report && report.plan.length > 0 ? (
        <section className="ws2-usage-plan" aria-labelledby="ws2-usage-plan">
          <div className="head">
            <h3 id="ws2-usage-plan">ChatGPT 套餐</h3>
            <button type="button" className="ws2-m-link" onClick={() => { void openExternal(PLAN_USAGE_URL).catch(() => undefined); }}>管理用量</button>
          </div>
          <table className="ws2-usage-table">
            <thead><tr><th scope="col">用途</th><th scope="col">调用</th><th scope="col">输入</th><th scope="col">输出</th></tr></thead>
            <tbody>
              {report.plan.map((row) => (
                <tr key={row.purpose}>
                  <th scope="row">{PLAN_PURPOSE[row.purpose]}</th>
                  <td>{row.calls}</td>
                  <td>{count(row.input_tokens)}</td>
                  <td>{count(row.output_tokens)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="ws2-m-note">这里看不到套餐还剩多少。</p>
        </section>
      ) : null}
    </div>
  );
}
