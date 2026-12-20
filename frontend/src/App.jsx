import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Activity, ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Clock3, Database, Moon, PanelLeftClose, PanelLeftOpen, RefreshCw, Search, Sun, TrendingUp, Zap } from 'lucide-react';
import { CandlestickSeries, HistogramSeries, LineSeries, createChart } from 'lightweight-charts';
import { get, post } from './api';

// const API_INDEX = 'NIFTY500';
const API_INDEX = 'NIFTY200';
const PAGE_SIZE = 25;
const RANGE_LENGTHS = { '1D': 2, '1W': 6, '1M': 22, '3M': 66, '6M': 132, '1Y': 252 };
const RANGE_DAYS = { '1D': 1, '1W': 7, '1M': 30, '3M': 90, '6M': 180, '1Y': 365 };
const RANGE_INTERVAL = { '1D': '1d', '1W': '1w', '1M': '1mo', '3M': '1w', '6M': '1w', '1Y': '1w', 'ALL': '1mo' };
const INTERVAL_LABELS = { '1d': 'Daily', '1w': 'Weekly', '1mo': 'Monthly' };
function rangeStartIndex(bars, range, interval = '1d') {
  if (!bars.length || range === 'ALL') return 0;
  if (range === '1D' && interval === '1d') return Math.max(0, bars.length - 2);
  const days = RANGE_DAYS[range];
  if (!days) return 0;
  const cutoffMs = Date.parse(bars[bars.length - 1].time) - days * 86400000;
  let idx = bars.findIndex(bar => Date.parse(bar.time) >= cutoffMs);
  if (idx === -1) idx = bars.length - 1;
  if (idx === bars.length - 1 && bars.length > 1) idx = bars.length - 2;
  return idx;
}
const signals = { APPROACHING: 'Approaching', VERY_CLOSE: 'Very close', DEVELOPING: 'Developing', CROSSED_TODAY: 'Crossed today', RECENT_CROSSOVER: 'Recent crossover' };
const price = v => v == null || !Number.isFinite(Number(v)) ? '—' : `₹${Number(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const number = (v, digits = 2) => v == null || !Number.isFinite(Number(v)) ? '—' : Number(v).toLocaleString('en-IN', { maximumFractionDigits: digits, minimumFractionDigits: digits });
const percent = v => v == null || !Number.isFinite(Number(v)) ? '—' : `${Number(v) > 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
const stamp = v => v ? new Date(v).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : 'No completed scan yet';

function routeFromHash() {
  const match = window.location.hash.match(/^#\/stocks\/([^/]+)$/);
  return match ? { page: 'stock', symbol: decodeURIComponent(match[1]).toUpperCase() } : { page: 'scanner' };
}

export default function App() {
  const [route, setRoute] = useState(routeFromHash);
  const [theme, setTheme] = useState(() => { try { return localStorage.getItem('market-pulse-theme') === 'light' ? 'light' : 'dark'; } catch { return 'dark'; } });
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => { try { return localStorage.getItem('market-pulse-sidebar-collapsed') === 'true'; } catch { return false; } });
  useEffect(() => { document.documentElement.dataset.theme = theme; try { localStorage.setItem('market-pulse-theme', theme); } catch { } }, [theme]);
  useEffect(() => { try { localStorage.setItem('market-pulse-sidebar-collapsed', String(sidebarCollapsed)); } catch { } }, [sidebarCollapsed]);
  useEffect(() => { const update = () => setRoute(routeFromHash()); window.addEventListener('hashchange', update); return () => window.removeEventListener('hashchange', update); }, []);
  const openStock = symbol => { window.location.hash = `/stocks/${encodeURIComponent(symbol)}`; };
  if (route.page === 'stock') return <StockDetail symbol={route.symbol} theme={theme} onBack={() => { window.location.hash = '/'; }} />;
  return <Scanner theme={theme} sidebarCollapsed={sidebarCollapsed} onToggleSidebar={() => setSidebarCollapsed(value => !value)} onToggleTheme={() => setTheme(value => value === 'dark' ? 'light' : 'dark')} onOpenStock={openStock} />;
}

function Scanner({ onOpenStock, theme, onToggleTheme, sidebarCollapsed, onToggleSidebar }) {
  const [data, setData] = useState({ items: [], total: 0, pages: 0, page: 1, summary: null });
  const [status, setStatus] = useState(null);
  const [historyStatus, setHistoryStatus] = useState(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [updatingHistory, setUpdatingHistory] = useState(false);
  const [error, setError] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [search, setSearch] = useState('');
  const [classification, setClassification] = useState('');
  const [macdBullish, setMacdBullish] = useState(false);
  const [rsiMin, setRsiMin] = useState('');
  const [rsiMax, setRsiMax] = useState('');
  const [page, setPage] = useState(1);
  const [sort, setSort] = useState('gap');
  const [order, setOrder] = useState('asc');

  useEffect(() => { const id = setTimeout(() => { setSearch(searchInput.trim()); setPage(1); }, 250); return () => clearTimeout(id); }, [searchInput]);
  const load = useCallback(async (signal) => {
    setLoading(true); setError('');
    try {
      const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE), sort_by: sort, order });
      if (search) params.set('search', search);
      if (classification) params.set('classification', classification);
      if (macdBullish) params.set('macd_bullish', 'true');
      if (rsiMin !== '') params.set('rsi_min', rsiMin);
      if (rsiMax !== '') params.set('rsi_max', rsiMax);
      const [results, scannerStatus, histStatus] = await Promise.all([
        get(`/api/scanner/results?${params}`, { signal }),
        get('/api/scanner/status', { signal }),
        get('/api/history/status', { signal }).catch(() => null),
      ]);
      setData(results); setStatus(scannerStatus); if (histStatus) setHistoryStatus(histStatus);
    } catch (e) { if (e.name !== 'AbortError') { setError(e.message); setData({ items: [], total: 0, pages: 0, page, summary: null }); } }
    finally { if (!signal?.aborted) setLoading(false); }
  }, [page, sort, order, search, classification, macdBullish, rsiMin, rsiMax]);
  useEffect(() => { const controller = new AbortController(); load(controller.signal); return () => controller.abort(); }, [load]);
  useEffect(() => {
    if (status?.status !== 'running') return;
    let cancelled = false;
    const id = setInterval(async () => {
      try {
        const next = await get('/api/scanner/status');
        if (cancelled) return;
        setStatus(next);
        if (next.status !== 'running') load();
      } catch {}
    }, 10000);
    return () => { cancelled = true; clearInterval(id); };
  }, [status?.status, load]);

  useEffect(() => {
    if (historyStatus?.status !== 'running') return;
    let cancelled = false;
    const id = setInterval(async () => {
      try {
        const next = await get('/api/history/status');
        if (!cancelled && next) setHistoryStatus(next);
      } catch {}
    }, 10000);
    return () => { cancelled = true; clearInterval(id); };
  }, [historyStatus?.status]);

  async function updateHistory() {
    setUpdatingHistory(true); setError('');
    try { await post(`/api/history/update?index=${API_INDEX}`); setHistoryStatus(s => ({ ...s, status: 'running', error: null })); }
    catch (e) { setError(e.message); }
    finally { setUpdatingHistory(false); }
  }
  async function runScan() {
    setRunning(true); setError('');
    try { await post(`/api/scanner/run?index=${API_INDEX}`); setStatus(s => ({ ...s, status: 'running' })); }
    catch (e) { setError(e.message); }
    finally { setRunning(false); }
  }
  function sortBy(key) { if (sort === key) setOrder(v => v === 'asc' ? 'desc' : 'asc'); else { setSort(key); setOrder(key === 'symbol' ? 'asc' : 'desc'); } setPage(1); }
  const summary = data.summary;
  const categoryOptions = useMemo(() => Object.entries(signals), []);
  const invalidRsi = rsiMin !== '' && rsiMax !== '' && Number(rsiMin) > Number(rsiMax);

  return <div className={`app-shell ${sidebarCollapsed ? 'sidebar-collapsed' : ''}`}><aside className="sidebar" id="market-pulse-sidebar"><div className="brand"><div className="brand-mark"><Activity size={19} /></div><span>market<span className="brand-accent">pulse</span></span></div><div className="workspace-label">WORKSPACE</div><div className="nav-item active"><Activity size={17} />Scanner</div><div className="sidebar-bottom"><div className="live-indicator"><i /> DAILY MARKET DATA</div><div className="sidebar-note">Research tools for<br />independent investors.</div><button className="theme-toggle" type="button" onClick={onToggleTheme} aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} mode`}><span className="theme-toggle-icon">{theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}</span><span>{theme === 'dark' ? 'Light mode' : 'Dark mode'}</span><span className="theme-state">{theme === 'dark' ? 'OFF' : 'ON'}</span></button><div className="profile"><div className="avatar">AS</div><div><b>Analyst workspace</b><small>Personal edition</small></div></div></div></aside>
    <main className="main"><header className="topbar"><div className="topbar-leading"><button className="sidebar-toggle" type="button" aria-label={sidebarCollapsed ? 'Expand Market Pulse sidebar' : 'Collapse Market Pulse sidebar'} aria-controls="market-pulse-sidebar" aria-expanded={!sidebarCollapsed} title={sidebarCollapsed ? 'Show Market Pulse sidebar' : 'Hide Market Pulse sidebar'} onClick={onToggleSidebar}>{sidebarCollapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}</button><div className="breadcrumb">Workspace <span>/</span> <b>EMA Scanner</b></div></div><div className="top-actions"><div className="market-status"><i /> NSE MARKET <span>·</span> DAILY</div></div></header>
      <section className="content"><div className="heading-row"><div><div className="eyebrow"><span className="eyebrow-dot" /> TECHNICAL SCREENER <span className="eyebrow-divider">/</span> NIFTY 500</div><h1>EMA Crossover Scanner</h1><p className="subtitle">Find convergence before the cross. Daily signals across the NIFTY 500 universe.</p></div><div className="heading-actions"><button className="secondary-button" onClick={updateHistory} disabled={historyStatus?.status === 'running' || updatingHistory}><Database size={16} className={historyStatus?.status === 'running' || updatingHistory ? 'spin' : ''} />{historyStatus?.status === 'running' || updatingHistory ? 'Updating data…' : 'Update market data'}</button><button className="run-button" onClick={runScan} disabled={status?.status === 'running' || running}><RefreshCw size={16} className={status?.status === 'running' || running ? 'spin' : ''} />{status?.status === 'running' || running ? 'Scanning…' : 'Run fresh scan'}</button></div></div>
        <div className="stats-grid"><Stat label="Stocks scanned" value={status?.last_successful_scan ? status.last_successful_scanned_count : '—'} icon={<Activity />} sub="Most recent completed scan" /><Stat label="Approaching" value={summary?.approaching ?? '—'} icon={<TrendingUp />} sub="Approaching + developing" /><Stat label="Very close" value={summary?.very_close ?? '—'} icon={<Zap />} sub="Gap within 0.25%" accent /><Stat label="Fresh crossovers" value={summary?.fresh_crossovers ?? '—'} icon={<ArrowUp />} sub="Today or last 3 sessions" /></div>
        <div className="table-card"><div className="table-head"><div><h2>Scan results</h2><p>{loading ? 'Loading the latest completed scan…' : `${data.total.toLocaleString()} matching signal${data.total === 1 ? '' : 's'}`}</p></div><div className="scan-stamp"><Clock3 size={14} /><span>Last successful scan: {stamp(status?.last_successful_scan)}</span><span className={`status-pill ${status?.status === 'success' ? 'ok' : ''}`}><i />{status?.status || 'connecting'}</span></div></div>
          <div className="controls"><label className="searchbox"><Search size={16} /><input value={searchInput} onChange={e => setSearchInput(e.target.value)} placeholder="Search symbol or company…" aria-label="Search stocks" /></label><div className="select-wrap"><select value={classification} onChange={e => { setClassification(e.target.value); setPage(1); }} aria-label="Filter by classification"><option value="">All signals</option>{categoryOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></div><button className={`filter-toggle ${macdBullish ? 'selected' : ''}`} onClick={() => { setMacdBullish(v => !v); setPage(1); }}>MACD bullish</button><label className="range-input">RSI <input type="number" min="0" max="100" placeholder="min" value={rsiMin} onChange={e => { setRsiMin(e.target.value); setPage(1); }} aria-label="Minimum RSI" /><span>–</span><input type="number" min="0" max="100" placeholder="max" value={rsiMax} onChange={e => { setRsiMax(e.target.value); setPage(1); }} aria-label="Maximum RSI" /></label></div>
          {invalidRsi && <div className="error-banner">Minimum RSI must be less than or equal to maximum RSI.</div>}
          {historyStatus?.status === 'failed' && historyStatus?.error && <div className="error-banner" role="alert">Market data update error: {historyStatus.error}</div>}
          {error && <div className="error-banner" role="alert">Scanner API error: {error}. Check that the FastAPI service is running and try again.</div>}
          <div className="table-scroll"><table><thead><tr><SortHeader label="SYMBOL" sort="symbol" active={sort} order={order} onSort={sortBy} /><SortHeader label="COMPANY" sort="name" active={sort} order={order} onSort={sortBy} /><SortHeader label="LATEST CLOSE" sort="close" active={sort} order={order} onSort={sortBy} /><SortHeader label="EMA 9" sort="ema9" active={sort} order={order} onSort={sortBy} /><SortHeader label="EMA 21" sort="ema21" active={sort} order={order} onSort={sortBy} /><SortHeader label="EMA GAP" sort="gap" active={sort} order={order} onSort={sortBy} /><SortHeader label="GAP CHANGE" sort="gap_change" active={sort} order={order} onSort={sortBy} /><SortHeader label="MACD" sort="macd" active={sort} order={order} onSort={sortBy} /><SortHeader label="MACD HIST." sort="macd_histogram" active={sort} order={order} onSort={sortBy} /><SortHeader label="RSI (14)" sort="rsi" active={sort} order={order} onSort={sortBy} /><SortHeader label="CLASSIFICATION" sort="classification" active={sort} order={order} onSort={sortBy} /></tr></thead><tbody>
            {loading ? <tr><td colSpan="11" className="empty"><div className="loading-skeleton" /><span>Loading scan results…</span></td></tr> : error ? <tr><td colSpan="11" className="empty"><div className="empty-icon"><Activity size={20} /></div><b>Results are unavailable</b><span>Reconnect to the API and retry the request.</span></td></tr> : invalidRsi ? <tr><td colSpan="11" className="empty">Correct the RSI range to view results.</td></tr> : data.items?.length ? data.items.map(row => <tr key={row.symbol} className={`clickable-row ${(row.streak_days ?? 0) >= 3 ? 'streak-3d' : ''}`} title={(row.streak_days ?? 0) >= 3 ? `Appeared in ${row.streak_days} consecutive daily scans` : undefined} tabIndex="0" role="link" aria-label={`Open ${row.symbol} detail`} onClick={() => onOpenStock(row.symbol)} onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpenStock(row.symbol); } }}><td><b className="row-symbol">{row.symbol}</b></td><td className="company-cell">{row.name || '—'}</td><td className="num strong">{price(row.latest_price ?? row.close)}</td><td className="num">{number(row.ema9)}</td><td className="num">{number(row.ema21)}</td><td className="num gap-value">{percent(row.gap_pct)}</td><td className={`num ${Number(row.gap_change) > 0 ? 'positive' : 'negative'}`}>{percent(row.gap_change)}</td><td className="num">{number(row.macd)}</td><td className={`num ${Number(row.macd_histogram) >= 0 ? 'positive' : 'negative'}`}>{number(row.macd_histogram)}</td><td className="num">{number(row.rsi14 ?? row.rsi, 1)}</td><td><span className={`signal ${row.classification?.toLowerCase()}`}>{signals[row.classification] || row.classification || '—'}</span></td></tr>) : <tr><td colSpan="11" className="empty"><div className="empty-icon"><Activity size={20} /></div><b>{status?.last_successful_scan ? 'No matching signals' : 'No completed scan yet'}</b><span>{status?.last_successful_scan ? 'Try another filter or run a fresh scan.' : 'Run a scan after configuring the stock universe and market data.'}</span></td></tr>}
          </tbody></table></div>
          <div className="table-foot"><span>Showing <b>{data.items?.length || 0}</b> of <b>{data.total || 0}</b> results</span><div className="pagination"><button disabled={page <= 1 || loading} onClick={() => setPage(v => v - 1)} aria-label="Previous page"><ChevronLeft size={15} /></button><span>Page {data.pages ? data.page : page} of {data.pages || 1}</span><button disabled={page >= (data.pages || 1) || loading} onClick={() => setPage(v => v + 1)} aria-label="Next page"><ChevronRight size={15} /></button></div><span><i /> Adjusted daily candles</span></div></div>
        <div className="footnote"><span><b>Signal methodology</b> · EMA 9 vs EMA 21 · Daily timeframe</span><span>For research only. Not investment advice.</span></div>
      </section></main></div>;
}

function StockDetail({ symbol, theme, onBack }) {
  const [data, setData] = useState(null); const [loading, setLoading] = useState(true); const [error, setError] = useState(''); const [range, setRange] = useState('1D'); const [signal, setSignal] = useState(null);
  const interval = RANGE_INTERVAL[range] || '1d';
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('');
    const encoded = encodeURIComponent(symbol);
    Promise.all([get(`/api/stocks/${encoded}`, { signal: controller.signal }), get(`/api/stocks/${encoded}/history?interval=${interval}`, { signal: controller.signal }), get(`/api/stocks/${encoded}/indicators?interval=${interval}`, { signal: controller.signal }), get(`/api/scanner/results?search=${encoded}&page=1&page_size=200`, { signal: controller.signal })])
      .then(([stock, history, indicators, scan]) => {
        const match = scan.items?.find(row => row.symbol?.toUpperCase() === symbol);
        setSignal(match || null); setData({ stock, bars: history.series || [], indicators: indicators.series || [] });
      })
      .catch(e => { if (e.name !== 'AbortError') setError(e.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [symbol, interval]);

  const bars = data?.bars || []; const indicators = data?.indicators || [];
  const latestBar = bars[bars.length - 1]; const latestIndicator = indicators[indicators.length - 1];
  const close = latestBar?.close;
  const startBar = bars.length > 1 ? bars[rangeStartIndex(bars, range, interval)] : null;
  const priceChange = startBar && close != null && startBar.close != null ? Number(close) - Number(startBar.close) : null;
  const pctChange = priceChange != null && Number(startBar.close) !== 0 ? (priceChange / Number(startBar.close)) * 100 : null;
  const closeChangeText = priceChange != null && pctChange != null ? `${priceChange > 0 ? '+' : priceChange < 0 ? '-' : ''}${price(Math.abs(priceChange))} (${percent(pctChange)}) · ${range}` : null;
  const closeChangeTone = priceChange > 0 ? 'positive' : priceChange < 0 ? 'negative' : '';
  const ema9 = latestIndicator?.ema9; const ema21 = latestIndicator?.ema21;
  const emaRelation = ema9 == null || ema21 == null ? 'Unavailable' : ema9 > ema21 ? 'EMA 9 above EMA 21' : ema9 < ema21 ? 'EMA 9 below EMA 21' : 'EMAs are equal';
  const histogram = latestIndicator?.macd_histogram;
  const histogramPrevious = indicators.length > 1 ? indicators[indicators.length - 2]?.macd_histogram : null;
  const histogramDirection = histogram == null ? 'Unavailable' : histogramPrevious == null ? 'No prior reading' : histogram > histogramPrevious ? 'Rising' : histogram < histogramPrevious ? 'Falling' : 'Unchanged';
  const macdStatus = latestIndicator?.macd == null || latestIndicator?.macd_signal == null ? 'Unavailable' : latestIndicator.macd > latestIndicator.macd_signal ? 'Bullish' : latestIndicator.macd < latestIndicator.macd_signal ? 'Bearish' : 'Neutral';
  const classification = signal?.classification ? (signals[signal.classification] || signal.classification) : 'No current scan signal';
  const description = data?.stock?.name || 'Company information unavailable';
  const isEmpty = data && bars.length === 0;

  return <div className="detail-shell"><header className="topbar"><button className="back-button" onClick={onBack}><ChevronLeft size={16} /> Back to scanner</button><span className="market-status">NSE · DAILY</span></header><main className="detail-content chart-detail">
    {loading ? <div className="detail-state">Loading {symbol} price history and indicators…</div> : error ? <div className="detail-state error-banner" role="alert">Could not load chart data for {symbol}: {error}. Check the API and historical dataset, then retry.</div> : <>
      <div className="detail-heading"><div><div className="eyebrow"><span className="eyebrow-dot" /> STOCK DETAIL · {INTERVAL_LABELS[interval].toUpperCase()}</div><h1>{symbol}</h1><p className="subtitle">{description}{data.stock.sector ? ` · ${data.stock.sector}` : ''}</p></div><span className="chart-date">{latestBar?.time || 'No daily candles'}</span></div>
      {isEmpty ? <div className="empty-chart-state"><Activity size={22} /><b>No historical candles available</b><span>Download daily market data for {symbol} to display its chart and indicators.</span></div> : <>
        <section className="chart-summary" aria-label="Latest market and indicator values"><ChartMetric label="Latest close" value={price(close)} sub={closeChangeText} subTone={closeChangeTone} /><ChartMetric label="EMA relationship" value={emaRelation} /><ChartMetric label="EMA gap" value={percent(latestIndicator?.gap_pct)} /><ChartMetric label="MACD status" value={macdStatus} /><ChartMetric label="Histogram direction" value={histogramDirection} /><ChartMetric label="RSI (14)" value={number(latestIndicator?.rsi14, 1)} /><ChartMetric label="Latest signal" value={classification} /></section>
        <div className="range-toolbar"><span>Historical range</span>{[['1D', '1D'], ['1W', '1W'], ['1M', '1M'], ['3M', '3M'], ['6M', '6M'], ['1Y', '1Y'], ['ALL', 'ALL']].map(([label, value]) => <button key={value} className={range === value ? 'active' : ''} onClick={() => setRange(value)}>{label}</button>)}<span className="chart-zoom-hint">Ctrl + scroll to zoom · scroll to move page</span></div>
        <CombinedChart range={range} interval={interval} bars={bars} indicators={indicators} theme={theme} />
        <div className="chart-attribution">TradingView Lightweight Charts™<br />Copyright (с) 2025 TradingView, Inc. <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TradingView</a></div>
        <p className="detail-note">Daily OHLCV prices and indicators are supplied by the scanner API. Prices use the backend’s split and dividend adjusted convention.</p>
      </>}
    </>}
  </main></div>;
}

function Stat({ label, value, icon, sub, accent }) { return <div className={`stat-card ${accent ? 'accent' : ''}`}><div className="stat-top"><span>{label}</span><div className="stat-icon">{icon}</div></div><div className="stat-value">{value}</div><div className="stat-sub">{sub}</div></div>; }
function ChartMetric({ label, value, sub, subTone }) { return <div className="chart-metric"><span>{label}</span><b>{value ?? '—'}</b>{sub ? <small className={`chart-metric-sub ${subTone || ''}`}>{sub}</small> : null}</div>; }
function SortHeader({ label, sort, active, order, onSort }) { return <th><button className={`th-sort ${active === sort ? 'is-active' : ''}`} onClick={() => onSort(sort)}>{label}{active === sort ? (order === 'asc' ? <ArrowUp size={12} /> : <ArrowDown size={12} />) : null}</button></th>; }

function ChartPanel({ kind, range, bars, indicators }) {
  const containerRef = useRef(null); const chartRef = useRef(null); const [hover, setHover] = useState(null);
  const title = kind === 'price' ? 'Price · EMA 9 · EMA 21' : kind === 'macd' ? 'MACD (12, 26, 9)' : 'RSI (14)';
  useEffect(() => {
    const container = containerRef.current; if (!container || !bars.length) return undefined;
    const chart = createChart(container, {
      autoSize: true,
      layout: { background: { type: 'solid', color: '#11151b' }, textColor: '#8993a0', attributionLogo: kind === 'price' },
      grid: { vertLines: { color: '#1d232b' }, horzLines: { color: '#1d232b' } },
      rightPriceScale: { borderColor: '#2a313a', scaleMargins: { top: 0.12, bottom: 0.12 } },
      timeScale: { borderColor: '#2a313a', timeVisible: false, rightOffset: 4, barSpacing: 7, minBarSpacing: 2 },
      crosshair: { vertLine: { color: '#697481', labelBackgroundColor: '#343d48' }, horzLine: { color: '#697481', labelBackgroundColor: '#343d48' } },
      handleScroll: { mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: false, pinch: true },
      localization: { locale: 'en-IN', priceFormatter: value => Number(value).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) },
    });
    chartRef.current = chart;
    const indMap = new Map(indicators.map(row => [row.time, row]));
    const getHoverTime = param => typeof param.time === 'string' ? param.time : param.time ? `${param.time.year}-${String(param.time.month).padStart(2, '0')}-${String(param.time.day).padStart(2, '0')}` : null;
    if (kind === 'price') {
      const candle = chart.addSeries(CandlestickSeries, { upColor: '#51c89a', downColor: '#e87878', borderVisible: false, wickUpColor: '#51c89a', wickDownColor: '#e87878', priceLineVisible: true });
      const ema9Series = chart.addSeries(LineSeries, { color: '#f1ba62', lineWidth: 2, priceLineVisible: false, lastValueVisible: true, title: 'EMA 9' });
      const ema21Series = chart.addSeries(LineSeries, { color: '#70a8ed', lineWidth: 2, priceLineVisible: false, lastValueVisible: true, title: 'EMA 21' });
      candle.setData(bars.filter(row => row.open != null && row.high != null && row.low != null && row.close != null).map(row => ({ time: row.time, open: row.open, high: row.high, low: row.low, close: row.close })));
      ema9Series.setData(bars.map(row => { const value = indMap.get(row.time)?.ema9; return value == null ? { time: row.time } : { time: row.time, value }; }));
      ema21Series.setData(bars.map(row => { const value = indMap.get(row.time)?.ema21; return value == null ? { time: row.time } : { time: row.time, value }; }));
      chart.subscribeCrosshairMove(param => {
        const time = getHoverTime(param); const bar = param.seriesData.get(candle); const a = param.seriesData.get(ema9Series); const b = param.seriesData.get(ema21Series);
        setHover(time && bar ? { time, open: bar.open, high: bar.high, low: bar.low, close: bar.close, ema9: a?.value ?? indMap.get(time)?.ema9, ema21: b?.value ?? indMap.get(time)?.ema21 } : null);
      });
    } else if (kind === 'macd') {
      const hist = chart.addSeries(HistogramSeries, { priceLineVisible: false, lastValueVisible: false, base: 0 });
      const macdLine = chart.addSeries(LineSeries, { color: '#75aafa', lineWidth: 2, priceLineVisible: false, title: 'MACD' });
      const signalLine = chart.addSeries(LineSeries, { color: '#f2b85f', lineWidth: 2, priceLineVisible: false, title: 'Signal' });
      hist.setData(bars.map(row => { const value = indMap.get(row.time)?.macd_histogram; return value == null ? { time: row.time } : { time: row.time, value, color: value >= 0 ? '#45b88b' : '#d96e77' }; }));
      macdLine.setData(bars.map(row => { const value = indMap.get(row.time)?.macd; return value == null ? { time: row.time } : { time: row.time, value }; }));
      signalLine.setData(bars.map(row => { const value = indMap.get(row.time)?.macd_signal; return value == null ? { time: row.time } : { time: row.time, value }; }));
      chart.subscribeCrosshairMove(param => { const time = getHoverTime(param); const m = param.seriesData.get(macdLine); const s = param.seriesData.get(signalLine); const h = param.seriesData.get(hist); setHover(time ? { time, macd: m?.value ?? indMap.get(time)?.macd, signal: s?.value ?? indMap.get(time)?.macd_signal, histogram: h?.value ?? indMap.get(time)?.macd_histogram } : null); });
    } else {
      const rsiSeries = chart.addSeries(LineSeries, { color: '#b48bea', lineWidth: 2, priceLineVisible: false, title: 'RSI 14', autoscaleInfoProvider: original => { const info = original(); if (!info) return info; return { ...info, priceRange: { minValue: 0, maxValue: 100 } }; } });
      rsiSeries.setData(bars.map(row => { const value = indMap.get(row.time)?.rsi14; return value == null ? { time: row.time } : { time: row.time, value }; }));
      rsiSeries.createPriceLine({ price: 70, color: '#cf7a77', lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: '70' });
      rsiSeries.createPriceLine({ price: 30, color: '#6f9fd5', lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: '30' });
      chart.subscribeCrosshairMove(param => { const time = getHoverTime(param); const point = param.seriesData.get(rsiSeries); setHover(time ? { time, rsi: point?.value ?? indMap.get(time)?.rsi14 } : null); });
    }
    const observer = new ResizeObserver(() => { if (container.clientWidth > 0) chart.resize(container.clientWidth, container.clientHeight || 300); });
    observer.observe(container);
    requestAnimationFrame(() => { if (container.clientWidth > 0) chart.resize(container.clientWidth, container.clientHeight || 300); chart.timeScale().fitContent(); });
    return () => { observer.disconnect(); chart.remove(); chartRef.current = null; };
  }, [kind, bars, indicators]);

  useEffect(() => {
    const chart = chartRef.current; if (!chart || !bars.length) return;
    const last = bars.length - 1;
    if (range === 'ALL') chart.timeScale().fitContent();
    else { const count = RANGE_LENGTHS[range] || bars.length; chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, last - count + 1), to: last + 2 }); }
  }, [range, bars]);

  const value = hover || null;
  const latest = indicators[indicators.length - 1] || {};
  return <section className={`chart-panel chart-panel-${kind}`}><div className="chart-panel-header"><h2>{title}</h2><div className="chart-readout">
    {kind === 'price' && <>{value ? <><span>{value.time}</span><span>O {number(value.open)}</span><span>H {number(value.high)}</span><span>L {number(value.low)}</span><span>C {number(value.close)}</span></> : <><span>EMA 9 <b>{number(latest.ema9)}</b></span><span>EMA 21 <b>{number(latest.ema21)}</b></span>{bars.length > 0 && <span>C <b>{price(bars[bars.length - 1].close)}</b></span>}</>}</>}
    {kind === 'macd' && <>{value ? <><span>{value.time}</span><span>MACD <b>{number(value.macd)}</b></span><span>Signal <b>{number(value.signal)}</b></span><span>Hist <b>{number(value.histogram)}</b></span></> : <><span>MACD <b>{number(latest.macd)}</b></span><span>Signal <b>{number(latest.macd_signal)}</b></span><span>Hist <b>{number(latest.macd_histogram)}</b></span></>}</>}
    {kind === 'rsi' && <>{value ? <><span>{value.time}</span><span>RSI 14 <b>{number(value.rsi, 1)}</b></span></> : <span>RSI 14 <b>{number(latest.rsi14, 1)}</b></span>}</>}
  </div></div><div className="chart-canvas" ref={containerRef} role="img" aria-label={`${title} historical chart for the selected stock`} /></section>;
}

function CombinedChart({ range, interval = '1d', bars, indicators, theme }) {
  const containerRef = useRef(null); const chartRef = useRef(null); const [hover, setHover] = useState(null);
  useEffect(() => {
    const container = containerRef.current; if (!container || !bars.length) return undefined;
    const colors = theme === 'light'
      ? { background: '#ffffff', text: '#627080', grid: '#e8edf2', border: '#d8e0e8', separator: '#d8e0e8', separatorHover: '#bdc9d5', crosshair: '#8190a0', crosshairLabel: '#465463', bullish: '#07845e', bearish: '#d54f55', ema21: '#3979b9', signal: '#b47400', rsi: '#7853a4', histBull: '#37a47d', histBear: '#d66b72', rsiHigh: '#c36b68', rsiLow: '#5686bb' }
      : { background: '#11151b', text: '#8993a0', grid: '#1d232b', border: '#2a313a', separator: '#303741', separatorHover: '#485463', crosshair: '#697481', crosshairLabel: '#343d48', bullish: '#51c89a', bearish: '#e87878', ema21: '#70a8ed', signal: '#f2b85f', rsi: '#b48bea', histBull: '#45b88b', histBear: '#d96e77', rsiHigh: '#cf7a77', rsiLow: '#6f9fd5' };
    const chart = createChart(container, {
      width: container.clientWidth, height: container.clientHeight,
      layout: { background: { type: 'solid', color: colors.background }, textColor: colors.text, attributionLogo: true, panes: { enableResize: true, separatorColor: colors.separator, separatorHoverColor: colors.separatorHover } },
      grid: { vertLines: { color: colors.grid }, horzLines: { color: colors.grid } },
      rightPriceScale: { borderColor: colors.border, scaleMargins: { top: 0.12, bottom: 0.12 } },
      timeScale: { borderColor: colors.border, timeVisible: false, rightOffset: 4, barSpacing: 7, minBarSpacing: 2 },
      crosshair: { vertLine: { color: colors.crosshair, labelBackgroundColor: colors.crosshairLabel }, horzLine: { color: colors.crosshair, labelBackgroundColor: colors.crosshairLabel } },
      handleScroll: { mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: false, pinch: true },
      localization: { locale: 'en-IN', priceFormatter: value => Number(value).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) },
    });
    chartRef.current = chart;
    const indMap = new Map(indicators.map(row => [row.time, row]));
    const candle = chart.addSeries(CandlestickSeries, { upColor: colors.bullish, downColor: colors.bearish, borderVisible: false, wickUpColor: colors.bullish, wickDownColor: colors.bearish, priceLineVisible: true }, 0);
    const ema9Series = chart.addSeries(LineSeries, { color: colors.bullish, lineWidth: 2, priceLineVisible: false, title: 'EMA 9' }, 0);
    const ema21Series = chart.addSeries(LineSeries, { color: colors.ema21, lineWidth: 2, priceLineVisible: false, title: 'EMA 21' }, 0);
    const hist = chart.addSeries(HistogramSeries, { priceLineVisible: false, lastValueVisible: false, base: 0 }, 1);
    const macdLine = chart.addSeries(LineSeries, { color: colors.bullish, lineWidth: 2, priceLineVisible: false, title: 'MACD' }, 1);
    const signalLine = chart.addSeries(LineSeries, { color: colors.signal, lineWidth: 2, priceLineVisible: false, title: 'Signal' }, 1);
    const rsiSeries = chart.addSeries(LineSeries, { color: colors.rsi, lineWidth: 2, priceLineVisible: false, title: 'RSI 14', autoscaleInfoProvider: original => { const info = original(); if (!info) return info; return { ...info, priceRange: { minValue: 0, maxValue: 100 } }; } }, 2);

    candle.setData(bars.filter(row => row.open != null && row.high != null && row.low != null && row.close != null).map(row => ({ time: row.time, open: row.open, high: row.high, low: row.low, close: row.close })));
    ema9Series.setData(bars.map(row => { const value = indMap.get(row.time)?.ema9; return value == null ? { time: row.time } : { time: row.time, value }; }));
    ema21Series.setData(bars.map(row => { const value = indMap.get(row.time)?.ema21; return value == null ? { time: row.time } : { time: row.time, value }; }));
    hist.setData(bars.map(row => { const value = indMap.get(row.time)?.macd_histogram; return value == null ? { time: row.time } : { time: row.time, value, color: value >= 0 ? colors.histBull : colors.histBear }; }));
    macdLine.setData(bars.map(row => { const indicator = indMap.get(row.time); const value = indicator?.macd; return value == null ? { time: row.time } : { time: row.time, value, color: indicator.macd >= indicator.macd_signal ? colors.bullish : colors.bearish }; }));
    signalLine.setData(bars.map(row => { const value = indMap.get(row.time)?.macd_signal; return value == null ? { time: row.time } : { time: row.time, value }; }));
    rsiSeries.setData(bars.map(row => { const value = indMap.get(row.time)?.rsi14; return value == null ? { time: row.time } : { time: row.time, value }; }));
    rsiSeries.createPriceLine({ price: 70, color: colors.rsiHigh, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: '70' });
    rsiSeries.createPriceLine({ price: 30, color: colors.rsiLow, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: '30' });

    const hoverHandler = param => {
      const time = typeof param.time === 'string' ? param.time : param.time ? `${param.time.year}-${String(param.time.month).padStart(2, '0')}-${String(param.time.day).padStart(2, '0')}` : null;
      if (!time) { setHover(null); return; }
      const bar = param.seriesData.get(candle); const ind = indMap.get(time);
      setHover({
        time, open: bar?.open, high: bar?.high, low: bar?.low, close: bar?.close,
        ema9: param.seriesData.get(ema9Series)?.value ?? ind?.ema9, ema21: param.seriesData.get(ema21Series)?.value ?? ind?.ema21,
        macd: param.seriesData.get(macdLine)?.value ?? ind?.macd, signal: param.seriesData.get(signalLine)?.value ?? ind?.macd_signal,
        histogram: param.seriesData.get(hist)?.value ?? ind?.macd_histogram, rsi: param.seriesData.get(rsiSeries)?.value ?? ind?.rsi14
      });
    };
    chart.subscribeCrosshairMove(hoverHandler);
    const ctrlWheelZoom = event => {
      if (!event.ctrlKey) return;
      event.preventDefault();
      const visible = chart.timeScale().getVisibleLogicalRange();
      if (!visible) return;
      const middle = (visible.from + visible.to) / 2;
      const currentWidth = visible.to - visible.from;
      const nextWidth = Math.max(6, Math.min(bars.length, currentWidth * Math.exp(event.deltaY * 0.001)));
      chart.timeScale().setVisibleLogicalRange({ from: middle - nextWidth / 2, to: middle + nextWidth / 2 });
    };
    container.addEventListener('wheel', ctrlWheelZoom, { passive: false });
    const resize = () => {
      const width = container.clientWidth; const height = container.clientHeight;
      if (!width || !height) return;
      chart.resize(width, height);
      const panes = chart.panes();
      if (panes.length >= 3) { panes[0].setHeight(Math.round(height * 0.52)); panes[1].setHeight(Math.round(height * 0.20)); panes[2].setHeight(Math.round(height * 0.20)); }
    };
    const observer = new ResizeObserver(resize); observer.observe(container);
    requestAnimationFrame(() => { resize(); chart.timeScale().fitContent(); });
    return () => { observer.disconnect(); container.removeEventListener('wheel', ctrlWheelZoom); chart.unsubscribeCrosshairMove(hoverHandler); chart.remove(); chartRef.current = null; };
  }, [bars, indicators, theme]);

  useEffect(() => {
    const chart = chartRef.current; if (!chart || !bars.length) return;
    const last = bars.length - 1;
    if (range === 'ALL' || range === '1D' || range === '1W' || range === '1M') chart.timeScale().fitContent();
    else { const from = rangeStartIndex(bars, range, interval); chart.timeScale().setVisibleLogicalRange({ from, to: last + 2 }); }
  }, [range, interval, bars]);

  const latest = indicators[indicators.length - 1] || {}; const value = hover;
  const display = value || latest;
  return <section className="chart-panel combined-chart-panel"><div className="chart-panel-header combined-chart-header"><h2>{INTERVAL_LABELS[interval] || 'Daily'} price and indicators</h2><div className="chart-legend"><span><i className="legend-ema9" />EMA 9 / bullish MACD</span><span><i className="legend-ema21" />EMA 21</span><span><i className="legend-signal" />MACD signal</span><span><i className="legend-rsi" />RSI 14</span></div></div><div className="combined-readout">
    <span>{display.time || bars[bars.length - 1]?.time || '—'}</span>{value && <><span>O {number(value.open)}</span><span>H {number(value.high)}</span><span>L {number(value.low)}</span><span>C {number(value.close)}</span></>}
    <span>EMA 9 <b className="bullish-text">{number(display.ema9)}</b></span><span>EMA 21 <b className="ema21-text">{number(display.ema21)}</b></span><span>MACD <b className={display.macd != null && display.signal != null && display.macd < display.signal ? 'bearish-text' : 'bullish-text'}>{number(display.macd)}</b></span><span>Signal <b className="signal-text">{number(display.macd_signal)}</b></span><span>Hist <b>{number(display.macd_histogram)}</b></span><span>RSI <b className="rsi-text">{number(display.rsi14, 1)}</b></span>
  </div><div className="chart-canvas combined-chart-canvas" ref={containerRef} role="img" aria-label="Daily candlestick, EMA, MACD and RSI panes sharing one synchronized timeline" /></section>;
}
