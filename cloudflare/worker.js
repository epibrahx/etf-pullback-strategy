// Martin Luk playbook scanner — Cloudflare Worker port of
// src/etf_pullback/martin_luk.py. Scanner only: no orders, no advice.
// Data: Yahoo Finance chart API (daily bars, 1y). Cached 15 minutes.

const DEFAULT_TICKERS = [
  "NVDA","AVGO","MSFT","AAPL","META","GOOGL","AMZN","TSLA","AMD","MU",
  "CRWD","PANW","NOW","NFLX","LLY","ISRG","VRTX","REGN","JPM","GS",
  "V","MA","COST","WMT","GE","CAT","AXON","UBER","XOM","FCX",
  "NEM","CEG","VST","PLD","EQIX","COIN","PLTR","APP","HOOD","MSTR",
];
// A-share universe mirrors src/etf_pullback/universe.py CN_SECTORS.
const CN_SECTORS = [{"code": "512480", "name": "半导体ETF", "holdings": [{"code": "688981", "name": "中芯国际"}, {"code": "002371", "name": "北方华创"}, {"code": "688041", "name": "海光信息"}, {"code": "688256", "name": "寒武纪"}, {"code": "603501", "name": "韦尔股份"}, {"code": "688012", "name": "中微公司"}, {"code": "688008", "name": "澜起科技"}, {"code": "603986", "name": "兆易创新"}]}, {"code": "515880", "name": "通信ETF", "holdings": [{"code": "300308", "name": "中际旭创"}, {"code": "300502", "name": "新易盛"}, {"code": "000063", "name": "中兴通讯"}, {"code": "601138", "name": "工业富联"}, {"code": "300394", "name": "天孚通信"}, {"code": "600522", "name": "中天科技"}, {"code": "600487", "name": "亨通光电"}, {"code": "300628", "name": "亿联网络"}]}, {"code": "512720", "name": "计算机ETF", "holdings": [{"code": "002230", "name": "科大讯飞"}, {"code": "688111", "name": "金山办公"}, {"code": "300033", "name": "同花顺"}, {"code": "600570", "name": "恒生电子"}, {"code": "603019", "name": "中科曙光"}, {"code": "000977", "name": "浪潮信息"}, {"code": "000938", "name": "紫光股份"}, {"code": "600845", "name": "宝信软件"}]}, {"code": "159732", "name": "消费电子ETF", "holdings": [{"code": "002475", "name": "立讯精密"}, {"code": "000725", "name": "京东方A"}, {"code": "688036", "name": "传音控股"}, {"code": "002241", "name": "歌尔股份"}, {"code": "300433", "name": "蓝思科技"}, {"code": "002938", "name": "鹏鼎控股"}, {"code": "002384", "name": "东山精密"}, {"code": "002600", "name": "领益智造"}]}, {"code": "516010", "name": "游戏传媒ETF", "holdings": [{"code": "002027", "name": "分众传媒"}, {"code": "300418", "name": "昆仑万维"}, {"code": "002555", "name": "三七互娱"}, {"code": "002602", "name": "世纪华通"}, {"code": "002517", "name": "恺英网络"}, {"code": "300002", "name": "神州泰岳"}, {"code": "300251", "name": "光线传媒"}, {"code": "300413", "name": "芒果超媒"}]}, {"code": "515790", "name": "光伏ETF", "holdings": [{"code": "300274", "name": "阳光电源"}, {"code": "601012", "name": "隆基绿能"}, {"code": "002129", "name": "TCL中环"}, {"code": "600438", "name": "通威股份"}, {"code": "688223", "name": "晶科能源"}, {"code": "688599", "name": "天合光能"}, {"code": "002459", "name": "晶澳科技"}, {"code": "605117", "name": "德业股份"}]}, {"code": "159755", "name": "电池ETF", "holdings": [{"code": "300750", "name": "宁德时代"}, {"code": "002594", "name": "比亚迪"}, {"code": "300014", "name": "亿纬锂能"}, {"code": "002050", "name": "三花智控"}, {"code": "002460", "name": "赣锋锂业"}, {"code": "002709", "name": "天赐材料"}, {"code": "002340", "name": "格林美"}, {"code": "603659", "name": "璞泰来"}]}, {"code": "516110", "name": "汽车ETF", "holdings": [{"code": "002594", "name": "比亚迪"}, {"code": "601127", "name": "赛力斯"}, {"code": "601633", "name": "长城汽车"}, {"code": "000625", "name": "长安汽车"}, {"code": "600104", "name": "上汽集团"}, {"code": "600660", "name": "福耀玻璃"}, {"code": "601689", "name": "拓普集团"}, {"code": "002920", "name": "德赛西威"}]}, {"code": "562500", "name": "机器人ETF", "holdings": [{"code": "300124", "name": "汇川技术"}, {"code": "688169", "name": "石头科技"}, {"code": "002236", "name": "大华股份"}, {"code": "688777", "name": "中控技术"}, {"code": "688017", "name": "绿的谐波"}, {"code": "002472", "name": "双环传动"}, {"code": "002747", "name": "埃斯顿"}, {"code": "300024", "name": "机器人"}]}, {"code": "512660", "name": "军工ETF", "holdings": [{"code": "600150", "name": "中国船舶"}, {"code": "600760", "name": "中航沈飞"}, {"code": "600893", "name": "航发动力"}, {"code": "002179", "name": "中航光电"}, {"code": "000768", "name": "中航西飞"}, {"code": "600862", "name": "中航高科"}, {"code": "300699", "name": "光威复材"}, {"code": "600372", "name": "中航机载"}]}, {"code": "512010", "name": "医药ETF", "holdings": [{"code": "600276", "name": "恒瑞医药"}, {"code": "300760", "name": "迈瑞医疗"}, {"code": "603259", "name": "药明康德"}, {"code": "600436", "name": "片仔癀"}, {"code": "300015", "name": "爱尔眼科"}, {"code": "688271", "name": "联影医疗"}, {"code": "002422", "name": "科伦药业"}, {"code": "688235", "name": "百济神州"}]}, {"code": "560080", "name": "中药ETF", "holdings": [{"code": "000538", "name": "云南白药"}, {"code": "600436", "name": "片仔癀"}, {"code": "000423", "name": "东阿阿胶"}, {"code": "600085", "name": "同仁堂"}, {"code": "000999", "name": "华润三九"}, {"code": "600332", "name": "白云山"}, {"code": "002603", "name": "以岭药业"}, {"code": "600566", "name": "济川药业"}]}, {"code": "512400", "name": "有色金属ETF", "holdings": [{"code": "601899", "name": "紫金矿业"}, {"code": "601600", "name": "中国铝业"}, {"code": "603993", "name": "洛阳钼业"}, {"code": "600547", "name": "山东黄金"}, {"code": "600111", "name": "北方稀土"}, {"code": "600489", "name": "中金黄金"}, {"code": "603799", "name": "华友钴业"}, {"code": "000807", "name": "云铝股份"}]}, {"code": "515220", "name": "煤炭ETF", "holdings": [{"code": "601088", "name": "中国神华"}, {"code": "601225", "name": "陕西煤业"}, {"code": "600188", "name": "兖矿能源"}, {"code": "601898", "name": "中煤能源"}, {"code": "000983", "name": "山西焦煤"}, {"code": "601699", "name": "潞安环能"}, {"code": "600985", "name": "淮北矿业"}, {"code": "601666", "name": "平煤股份"}]}, {"code": "159870", "name": "化工ETF", "holdings": [{"code": "600309", "name": "万华化学"}, {"code": "000792", "name": "盐湖股份"}, {"code": "600989", "name": "宝丰能源"}, {"code": "600160", "name": "巨化股份"}, {"code": "600426", "name": "华鲁恒升"}, {"code": "002493", "name": "荣盛石化"}, {"code": "600346", "name": "恒力石化"}, {"code": "002601", "name": "龙佰集团"}]}, {"code": "159611", "name": "电力ETF", "holdings": [{"code": "600900", "name": "长江电力"}, {"code": "601985", "name": "中国核电"}, {"code": "600905", "name": "三峡能源"}, {"code": "600886", "name": "国投电力"}, {"code": "600795", "name": "国电电力"}, {"code": "600011", "name": "华能国际"}, {"code": "600674", "name": "川投能源"}, {"code": "003816", "name": "中国广核"}]}, {"code": "512880", "name": "证券ETF", "holdings": [{"code": "600030", "name": "中信证券"}, {"code": "300059", "name": "东方财富"}, {"code": "601688", "name": "华泰证券"}, {"code": "601211", "name": "国泰君安"}, {"code": "600999", "name": "招商证券"}, {"code": "000776", "name": "广发证券"}, {"code": "601995", "name": "中金公司"}, {"code": "601066", "name": "中信建投"}]}, {"code": "512800", "name": "银行ETF", "holdings": [{"code": "600036", "name": "招商银行"}, {"code": "601166", "name": "兴业银行"}, {"code": "601398", "name": "工商银行"}, {"code": "601328", "name": "交通银行"}, {"code": "601288", "name": "农业银行"}, {"code": "600919", "name": "江苏银行"}, {"code": "002142", "name": "宁波银行"}, {"code": "000001", "name": "平安银行"}]}, {"code": "512890", "name": "红利低波ETF", "holdings": [{"code": "601088", "name": "中国神华"}, {"code": "601225", "name": "陕西煤业"}, {"code": "601328", "name": "交通银行"}, {"code": "601288", "name": "农业银行"}, {"code": "601006", "name": "大秦铁路"}, {"code": "600019", "name": "宝钢股份"}, {"code": "600028", "name": "中国石化"}, {"code": "600585", "name": "海螺水泥"}]}, {"code": "515170", "name": "食品饮料ETF", "holdings": [{"code": "600519", "name": "贵州茅台"}, {"code": "000858", "name": "五粮液"}, {"code": "600887", "name": "伊利股份"}, {"code": "000568", "name": "泸州老窖"}, {"code": "600809", "name": "山西汾酒"}, {"code": "603288", "name": "海天味业"}, {"code": "002304", "name": "洋河股份"}, {"code": "605499", "name": "东鹏饮料"}]}, {"code": "159996", "name": "家电ETF", "holdings": [{"code": "000333", "name": "美的集团"}, {"code": "000651", "name": "格力电器"}, {"code": "600690", "name": "海尔智家"}, {"code": "002050", "name": "三花智控"}, {"code": "688169", "name": "石头科技"}, {"code": "600060", "name": "海信视像"}, {"code": "000921", "name": "海信家电"}, {"code": "002032", "name": "苏泊尔"}]}, {"code": "516970", "name": "基建50ETF", "holdings": [{"code": "601668", "name": "中国建筑"}, {"code": "601390", "name": "中国中铁"}, {"code": "601186", "name": "中国铁建"}, {"code": "601800", "name": "中国交建"}, {"code": "601669", "name": "中国电建"}, {"code": "601618", "name": "中国中冶"}, {"code": "601117", "name": "中国化学"}, {"code": "600039", "name": "四川路桥"}]}, {"code": "512200", "name": "房地产ETF", "holdings": [{"code": "600048", "name": "保利发展"}, {"code": "000002", "name": "万科A"}, {"code": "001979", "name": "招商蛇口"}, {"code": "600515", "name": "海南机场"}, {"code": "600895", "name": "张江高科"}, {"code": "002244", "name": "滨江集团"}, {"code": "600325", "name": "华发股份"}, {"code": "601155", "name": "新城控股"}]}, {"code": "159662", "name": "交运ETF", "holdings": [{"code": "601919", "name": "中远海控"}, {"code": "601816", "name": "京沪高铁"}, {"code": "002352", "name": "顺丰控股"}, {"code": "601006", "name": "大秦铁路"}, {"code": "600009", "name": "上海机场"}, {"code": "600115", "name": "中国东航"}, {"code": "600029", "name": "南方航空"}, {"code": "601872", "name": "招商轮船"}]}];
const CN_BENCHMARK = "510300"; // 沪深300ETF
const CN_BREADTH = "512100";   // 中证1000ETF, breadth proxy vs 沪深300
const BENCHMARK = "QQQ";
const BREADTH = "IWM";
const RISK = 0.003, MAX_POS = 0.22, MAX_STOP = 0.07;

const ema = (xs, span) => {
  const k = 2 / (span + 1); let e = xs[0];
  for (let i = 1; i < xs.length; i++) e = xs[i] * k + e * (1 - k);
  return e;
};
const emaAt = (xs, span, back) => ema(xs.slice(0, xs.length - back), span);
const median = (xs) => { const s = [...xs].sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
const adrPct = (bars) => median(bars.slice(-20).map(b => (b.h - b.l) / b.c));
const anchoredVwap = (bars, from) => {
  let pv = 0, v = 0;
  for (let i = from; i < bars.length; i++) {
    pv += (bars[i].h + bars[i].l + bars[i].c) / 3 * bars[i].v; v += bars[i].v;
  }
  return v > 0 ? pv / v : bars[bars.length - 1].c;
};

function sizePosition(entry, stop, capital, direction, lotSize = 1) {
  const stopPct = direction === "long" ? (entry - stop) / entry : (stop - entry) / entry;
  if (stopPct <= 0 || stopPct > MAX_STOP) return null;
  const amount = Math.min((capital * RISK) / stopPct, capital * MAX_POS);
  const shares = Math.floor(amount / entry / lotSize) * lotSize;
  if (shares <= 0) return null;
  return { stop: +stop.toFixed(2), stopPct: +(stopPct * 100).toFixed(2),
           shares, weightPct: +(shares * entry / capital * 100).toFixed(1) };
}

export function analyze(ticker, bars, capital = 100000, opts = {}) {
  if (!bars || bars.length < 80) return { ticker, name: opts.name || "", sector: opts.sector || "", error: "insufficient data" };
  const closes = bars.map(b => b.c);
  const n = bars.length, last = bars[n - 1], prev = bars[n - 2];
  const e9 = ema(closes, 9), e21 = ema(closes, 21),
        e50 = ema(closes, 50), e150 = ema(closes, 150);
  const cls = last.c > e50 && last.c > e150 ? "LEADING"
            : last.c < e50 && last.c < e150 ? "LAGGING" : "MEDIOCRE";
  const adr = adrPct(bars);
  const extAdr = adr > 0 ? (last.c / e9 - 1) / adr : 0;
  const signals = [];

  // Pullback long: uptrend, dip to rising 9/21 EMA or anchored VWAP, reclaim.
  const recentLow = Math.min(...bars.slice(-3).map(b => b.l));
  const swingHighPos = n - 25 + bars.slice(-25).reduce((m, b, i, a) => b.h > a[m].h ? i : m, 0);
  if (last.c > e50 && e50 >= emaAt(closes, 50, 5) * 0.998 &&
      Math.max(...bars.slice(-25).map(b => b.h)) >= e21 * 1.03) {
    const supports = [["9 EMA", e9], ["21 EMA", e21], ["锚定VWAP", anchoredVwap(bars, swingHighPos)]];
    const touched = supports.filter(([, lvl]) =>
      recentLow >= lvl * 0.965 && recentLow <= lvl * 1.02 && last.c >= lvl);
    const reclaim = touched.some(([, lvl]) => recentLow < lvl && lvl <= last.c);
    const reversal = last.c > last.o && last.c > prev.c && last.c > prev.h;
    if (touched.length && (reclaim || reversal)) {
      const [name, lvl] = touched.sort((a, b) => b[1] - a[1])[0];
      const pos = sizePosition(last.c, recentLow * 0.995, capital, "long", opts.lotSize || 1);
      if (pos) signals.push({ type: "ML_PULLBACK_LONG", direction: "long",
        level: +lvl.toFixed(2), reasons: [`回调至${name}并收回`, reclaim ? "undercut and reclaim" : "阳线反转确认"], ...pos });
    }
  }

  // Rally short: broken name into falling resistance, failing.
  const recentHigh = Math.max(...bars.slice(-3).map(b => b.h));
  const swingLowPos = n - 25 + bars.slice(-25).reduce((m, b, i, a) => b.l < a[m].l ? i : m, 0);
  if (last.c < e50 && e50 <= emaAt(closes, 50, 5) * 1.002) {
    const resistances = [["9 EMA", e9], ["21 EMA", e21], ["50 EMA", e50],
                         ["锚定VWAP", anchoredVwap(bars, swingLowPos)]];
    const tested = resistances.filter(([, lvl]) =>
      recentHigh >= lvl * 0.98 && recentHigh <= lvl * 1.035 && last.c <= lvl);
    const failed = tested.some(([, lvl]) => recentHigh > lvl && lvl >= last.c);
    const reversal = last.c < last.o && last.c < prev.c && last.c < prev.l;
    if (tested.length && (failed || reversal)) {
      const [name, lvl] = tested.sort((a, b) => a[1] - b[1])[0];
      const pos = sizePosition(last.c, recentHigh * 1.005, capital, "short", opts.lotSize || 1);
      if (pos) signals.push({ type: "ML_RALLY_SHORT", direction: "short",
        level: +lvl.toFixed(2), reasons: [`反弹至下降${name}阻力并失败`], ...pos });
    }
  }

  // Parabolic short: climax extension, repeated gap-ups, failed final push.
  let gaps = 0;
  for (let i = n - 6; i < n; i++) if (bars[i].o > bars[i - 1].h) gaps++;
  const volSurge = Math.max(...bars.slice(-3).map(b => b.v)) >=
    1.8 * (bars.slice(-23, -3).reduce((s, b) => s + b.v, 0) / 20);
  if (extAdr >= 8 && gaps >= 2 && volSurge && last.c < last.o && last.c < prev.l) {
    const pos = sizePosition(last.c, Math.max(...bars.slice(-3).map(b => b.h)) * 1.005, capital, "short", opts.lotSize || 1);
    if (pos) signals.push({ type: "ML_PARABOLIC_SHORT", direction: "short",
      level: +e9.toFixed(2), reasons: [`高于9 EMA 约 ${extAdr.toFixed(0)} 倍 ADR`, `近6日 ${gaps} 次跳空后失败`], ...pos });
  }

  // Fake-out (UTAD): parabolic run, sharp drop, recovery to old high, failure.
  if (n >= 120) {
    const win = bars.slice(-90);
    const peakPos = n - 90 + win.reduce((m, b, i, a) => b.h > a[m].h ? i : m, 0);
    const peak = bars[peakPos].h;
    const runStart = closes[Math.max(peakPos - 60, 0)];
    if (peak / runStart - 1 >= 0.8 && peakPos < n - 5) {
      const after = bars.slice(peakPos + 1);
      const sharpDrop = Math.min(...after.map(b => b.l)) <= peak * 0.85;
      const recovered = Math.max(...after.map(b => b.h)) >= peak * 0.97;
      const failing = last.c < e9 && last.c < last.o && last.c < prev.l &&
        Math.max(...bars.slice(-10).map(b => b.h)) >= peak * 0.97;
      if (sharpDrop && recovered && failing) {
        const pos = sizePosition(last.c, Math.max(e9, prev.h) * 1.01, capital, "short", opts.lotSize || 1);
        if (pos) signals.push({ type: "ML_FAKEOUT_SHORT", direction: "short",
          level: +peak.toFixed(2), reasons: ["抛物线后急跌，修复至旧高失败（UTAD）"], ...pos });
      }
    }
  }

  if (opts.market === "CN") {
    for (const sig of signals) {
      if (sig.direction === "short") {
        sig.type = sig.type.replace("_SHORT", "_RISK");
        sig.direction = "trim";
        sig.shares = 0; sig.weightPct = 0;
        sig.reasons.push("A股做空受限，作为减仓/回避信号，T+1 次日执行");
      } else {
        sig.reasons.push("T+1：信号次日执行，止损当日不可卖");
      }
    }
    const limitPct = /^(688|300|301)/.test(ticker) ? 0.198 : 0.098;
    if (last.c / prev.c - 1 >= limitPct && last.c >= last.h * 0.999) {
      signals.push({ type: "LIMIT_UP_LOCKED", direction: "avoid", level: +last.c.toFixed(2),
        stop: +last.c.toFixed(2), stopPct: 0, shares: 0, weightPct: 0,
        reasons: ["涨停收盘，可能无法买入，不追"] });
    }
  }
  return { ticker, name: opts.name || "", sector: opts.sector || "",
    close: +last.c.toFixed(2), date: last.date, class: cls,
    ema9: +e9.toFixed(2), ema21: +e21.toFixed(2), ema50: +e50.toFixed(2),
    ema150: +e150.toFixed(2), adrPct: +(adr * 100).toFixed(2),
    extAdr: +extAdr.toFixed(1), signals };
}

async function fetchBars(ticker) {
  const url = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(ticker)}?range=1y&interval=1d`;
  const res = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0" } });
  if (!res.ok) throw new Error(`${ticker} HTTP ${res.status}`);
  const json = await res.json();
  const r = json.chart.result[0];
  const q = r.indicators.quote[0];
  return r.timestamp.map((t, i) => ({
    date: new Date(t * 1000).toISOString().slice(0, 10),
    o: q.open[i], h: q.high[i], l: q.low[i], c: q.close[i], v: q.volume[i] || 0,
  })).filter(b => b.c != null && b.h != null && b.l != null);
}


// A-share daily bars: Tencent qfq first, Sina fallback (same sources and
// order as src/etf_pullback/data.py fetch_cn_one, minus Eastmoney/akshare
// which cannot run in a Worker).
const cnSymbol = (code) =>
  code.startsWith("5") || code.startsWith("6") ? `sh${code}`
  : code.startsWith("4") || code.startsWith("8") ? `bj${code}` : `sz${code}`;

async function fetchCnBars(code, bars = 320) {
  const sym = cnSymbol(code);
  try {
    const url = `https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=${sym},day,,,${bars},qfq`;
    const res = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0" } });
    if (!res.ok) throw new Error(`tencent HTTP ${res.status}`);
    const json = await res.json();
    const rows = json.data?.[sym]?.qfqday || json.data?.[sym]?.day || [];
    if (!rows.length) throw new Error("tencent empty");
    // Tencent row order: [date, open, close, high, low, volume, ...]
    return rows.map(r => ({ date: r[0], o: +r[1], c: +r[2], h: +r[3], l: +r[4], v: +r[5] || 0 }))
      .filter(b => b.c > 0);
  } catch {
    const url = `https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData?symbol=${sym}&scale=240&ma=no&datalen=${bars}`;
    const res = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0" } });
    if (!res.ok) throw new Error(`sina HTTP ${res.status}`);
    const rows = await res.json();
    return rows.map(r => ({ date: r.day, o: +r.open, c: +r.close, h: +r.high, l: +r.low, v: +r.volume || 0 }))
      .filter(b => b.c > 0);
  }
}

async function fetchBatch(codes, fetcher) {
  const out = {};
  for (let i = 0; i < codes.length; i += 8) {
    await Promise.all(codes.slice(i, i + 8).map(async (c) => {
      try { out[c] = await fetcher(c); } catch { out[c] = null; }
    }));
  }
  return out;
}

// Two-stage A-share scan within the Worker subrequest budget:
// 24 sector ETFs + 2 benchmarks, then holdings of the top 3 sectors.
export async function scanCn(capital = 500000, customCodes = null) {
  if (customCodes?.length) {
    const barsBy = await fetchBatch([...customCodes, CN_BENCHMARK, CN_BREADTH], fetchCnBars);
    const rows = customCodes.map(c => analyze(c, barsBy[c], capital,
      { market: "CN", lotSize: 100 }));
    return { asOf: new Date().toISOString(), market: "CN", capital,
      health: healthOf(rows, barsBy[CN_BREADTH], barsBy[CN_BENCHMARK], "中证1000", "沪深300"),
      signals: collectSignals(rows), rows, sectors: [] };
  }
  const etfCodes = CN_SECTORS.map(s => s.code);
  const barsBy = await fetchBatch([...etfCodes, CN_BENCHMARK, CN_BREADTH], fetchCnBars);
  const sectorRows = CN_SECTORS.map(sec => {
    const bars = barsBy[sec.code];
    const row = analyze(sec.code, bars, capital, { market: "CN", lotSize: 100, name: sec.name });
    const closes = bars?.map(b => b.c) || [];
    row.momentum = closes.length > 61
      ? +(((closes.at(-1) / closes.at(-21) - 1) + (closes.at(-1) / closes.at(-61) - 1)) / 2 * 100).toFixed(2)
      : null;
    return { ...row, sector: sec };
  });
  const topSectors = sectorRows
    .filter(r => !r.error && r.class === "LEADING")
    .sort((a, b) => b.momentum - a.momentum).slice(0, 3);
  const holdings = [];
  const seen = new Set();
  for (const ts of topSectors) {
    for (const h of ts.sector.holdings.slice(0, 4)) {
      if (!seen.has(h.code)) { seen.add(h.code); holdings.push({ ...h, sectorName: ts.sector.name }); }
    }
  }
  const holdingBars = await fetchBatch(holdings.map(h => h.code), fetchCnBars);
  const rows = holdings.map(h => analyze(h.code, holdingBars[h.code], capital,
    { market: "CN", lotSize: 100, name: h.name, sector: h.sectorName }));
  const health = healthOf(sectorRows, barsBy[CN_BREADTH], barsBy[CN_BENCHMARK], "中证1000", "沪深300");
  return { asOf: new Date().toISOString(), market: "CN", capital, health,
    signals: collectSignals(rows), rows,
    sectors: sectorRows.map(({ sector, signals, ...r }) => r) };
}

function collectSignals(rows) {
  return rows.flatMap(r => r.signals?.map(s =>
    ({ ticker: r.ticker, name: r.name || "", sector: r.sector || "", close: r.close, ...s })) || []);
}

function healthOf(rows, breadthBars, benchBars, breadthName, benchName) {
  const counts = { LEADING: 0, MEDIOCRE: 0, LAGGING: 0 };
  rows.forEach(r => { if (counts[r.class] !== undefined) counts[r.class]++; });
  const total = counts.LEADING + counts.MEDIOCRE + counts.LAGGING;
  const leadingRatio = total ? counts.LEADING / total : 0;
  let score = leadingRatio; const reasons = [`Leading ${counts.LEADING}/${total}`];
  const b = breadthBars, m = benchBars;
  if (b?.length > 21 && m?.length > 21) {
    const br = b[b.length - 1].c / b[b.length - 21].c - 1;
    const mr = m[m.length - 1].c / m[m.length - 21].c - 1;
    if (br < mr - 0.02) { score -= 0.15; reasons.push(`${breadthName} 落后 ${benchName} ${((mr - br) * 100).toFixed(1)}%（20日）`); }
    else if (br > mr) { score += 0.05; reasons.push(`${breadthName} 跑赢 ${benchName}，参与度健康`); }
  }
  const regime = !total ? "NEUTRAL" : score >= 0.55 ? "RISK_ON" : score <= 0.30 ? "RISK_OFF" : "NEUTRAL";
  return { ...counts, leadingRatio: +leadingRatio.toFixed(2), regime, reasons };
}

export async function scan(tickers, capital) {
  const all = [...new Set([...tickers, BENCHMARK, BREADTH])];
  const barsBy = {};
  for (let i = 0; i < all.length; i += 8) {
    await Promise.all(all.slice(i, i + 8).map(async (t) => {
      try { barsBy[t] = await fetchBars(t); } catch { barsBy[t] = null; }
    }));
  }
  const rows = tickers.map(t => analyze(t, barsBy[t], capital));
  const counts = { LEADING: 0, MEDIOCRE: 0, LAGGING: 0 };
  rows.forEach(r => { if (counts[r.class] !== undefined) counts[r.class]++; });
  const total = counts.LEADING + counts.MEDIOCRE + counts.LAGGING;
  const leadingRatio = total ? counts.LEADING / total : 0;
  let score = leadingRatio; const reasons = [`Leading ${counts.LEADING}/${total}`];
  const b = barsBy[BREADTH], m = barsBy[BENCHMARK];
  if (b?.length > 21 && m?.length > 21) {
    const br = b[b.length - 1].c / b[b.length - 21].c - 1;
    const mr = m[m.length - 1].c / m[m.length - 21].c - 1;
    if (br < mr - 0.02) { score -= 0.15; reasons.push(`IWM 落后 QQQ ${((mr - br) * 100).toFixed(1)}%（20日）`); }
    else if (br > mr) { score += 0.05; reasons.push("IWM 跑赢 QQQ，参与度健康"); }
  }
  const regime = !total ? "NEUTRAL" : score >= 0.55 ? "RISK_ON" : score <= 0.30 ? "RISK_OFF" : "NEUTRAL";
  return { asOf: new Date().toISOString(), capital,
    health: { ...counts, leadingRatio: +leadingRatio.toFixed(2), regime, reasons },
    signals: rows.flatMap(r => r.signals?.map(s => ({ ticker: r.ticker, close: r.close, ...s })) || []),
    rows };
}

const SIG_LABEL = { ML_PULLBACK_LONG: "回调多", ML_RALLY_SHORT: "反弹空",
  ML_PARABOLIC_SHORT: "抛物线空", ML_FAKEOUT_SHORT: "假突破空",
  ML_RALLY_RISK: "反弹风险", ML_PARABOLIC_RISK: "抛物线风险",
  ML_FAKEOUT_RISK: "假突破风险", LIMIT_UP_LOCKED: "涨停不追" };
const esc = (s) => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function renderHtml(data) {
  const h = data.health;
  const fmt = (n) => Number(n).toFixed(2);
  const total = Math.max(h.LEADING + h.MEDIOCRE + h.LAGGING, 1);
  const pct = (n) => (n / total * 100).toFixed(1);
  const regimeCls = h.regime === "RISK_ON" ? "on" : h.regime === "RISK_OFF" ? "off" : "mid";
  const regimeText = h.regime === "RISK_ON" ? "进攻" : h.regime === "RISK_OFF" ? "防守" : "中性";

  const sigRows = data.signals.map(s => `
    <details class="row" role="row">
      <summary>
        <span class="main" role="cell"><span class="name">${esc(s.name || s.ticker)}</span>
        <span class="sub">${esc(s.ticker)}${s.sector ? " · " + esc(s.sector) : ""}</span></span>
        <span class="tag ${esc(s.direction)}" role="cell">${esc(SIG_LABEL[s.type] || s.type)}</span>
        <span class="nums" role="cell"><span class="price">${fmt(s.close)}</span>
        <span class="sub">止损 ${fmt(s.stop)}${s.shares ? ` · ${s.shares}股 · ${s.weightPct}%` : ""}</span></span>
      </summary>
      <div class="detail">${esc(s.reasons.join(" · "))}</div>
    </details>`).join("");

  const rows = data.rows.map(r => r.error
    ? `<div class="row static" role="row"><span class="main" role="cell"><span class="name">${esc(r.name || r.ticker)}</span>
       <span class="sub">${esc(r.ticker)}</span></span><span class="sub">${esc(r.error)}</span></div>`
    : `<div class="row static" role="row">
        <span class="dot ${r.class}" aria-hidden="true"></span>
        <span class="main" role="cell"><span class="name">${esc(r.name || r.ticker)}</span>
        <span class="sub">${esc(r.ticker)} · ${r.class}</span></span>
        <span class="nums" role="cell"><span class="price">${fmt(r.close)}</span>
        <span class="sub">ADR ${Number(r.adrPct).toFixed(1)}% · Ext ${fmt(r.extAdr)}</span></span>
      </div>`).join("");

  const isCn = data.market === "CN";
  return `<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b0c0e">
<title>Martin Luk Scanner</title><style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
:root{--bg:#0b0c0e;--card:#13151a;--line:rgba(255,255,255,.07);--text:#eceef2;
--dim:#8b909c;--green:#3ecf82;--red:#f0615c;--amber:#e0aa3e}
body{background:var(--bg);color:var(--text);margin:0;
font:clamp(14px,3.8vw,15px)/1.45 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Microsoft YaHei",sans-serif;
font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased}
.num,.price{font-family:ui-monospace,"SF Mono",Menlo,monospace}
.topbar{position:sticky;top:0;z-index:10;display:flex;align-items:center;gap:10px;
padding:calc(10px + env(safe-area-inset-top)) 16px 10px;
background:rgba(11,12,14,.82);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
border-bottom:1px solid var(--line);white-space:nowrap}
.topbar h1{font-size:clamp(16px,4.4vw,18px);font-weight:650;letter-spacing:.01em;margin:0}
.topbar .when{margin-left:auto;color:var(--dim);font-size:12px}
main{max-width:720px;margin-inline:auto;padding:16px 16px calc(96px + env(safe-area-inset-bottom))}
.health{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
.health .line{display:flex;align-items:baseline;gap:10px;white-space:nowrap}
.regime{font-size:clamp(20px,5.6vw,24px);font-weight:700}
.regime.on{color:var(--green)} .regime.off{color:var(--red)} .regime.mid{color:var(--amber)}
.health .note{color:var(--dim);font-size:13px;overflow:hidden;text-overflow:ellipsis}
.bar{display:flex;height:6px;border-radius:3px;overflow:hidden;margin:14px 0 10px;background:#1c1f26}
.bar i{display:block;height:100%}
.bar .l{background:var(--green)} .bar .m{background:var(--amber)} .bar .g{background:var(--red)}
.counts{display:flex;gap:16px;font-size:13px;color:var(--dim);white-space:nowrap}
.counts b{color:var(--text);font-weight:600}
h2{font-size:13px;font-weight:600;letter-spacing:.1em;text-transform:uppercase;
color:var(--dim);margin:24px 2px 8px}
.list{background:var(--card);border:1px solid var(--line);border-radius:16px;overflow:hidden}
.row{border-bottom:1px solid var(--line)}
.row:last-child{border-bottom:none}
.row summary,.row.static{display:flex;align-items:center;gap:10px;min-height:56px;
padding:8px 14px;cursor:pointer;list-style:none;white-space:nowrap}
.row summary::-webkit-details-marker{display:none}
.row summary:active{background:rgba(255,255,255,.04)}
.row.static{cursor:default}
.main{flex:1;min-width:0;display:flex;flex-direction:column}
.name{font-weight:600;font-size:clamp(14px,3.9vw,15px);overflow:hidden;text-overflow:ellipsis}
.sub{color:var(--dim);font-size:12px;overflow:hidden;text-overflow:ellipsis}
.nums{display:flex;flex-direction:column;align-items:flex-end}
.price{font-size:clamp(14px,3.9vw,15px);font-weight:600}
.tag{font-size:12px;font-weight:600;padding:3px 9px;border-radius:999px;flex:none}
.tag.long{color:var(--green);background:rgba(62,207,130,.13)}
.tag.trim{color:var(--amber);background:rgba(224,170,62,.13)}
.tag.avoid{color:var(--red);background:rgba(240,97,92,.13)}
.detail{padding:0 14px 12px;color:var(--dim);font-size:13px;line-height:1.6}
.dot{width:8px;height:8px;border-radius:50%;flex:none}
.dot.LEADING{background:var(--green)} .dot.MEDIOCRE{background:var(--amber)} .dot.LAGGING{background:var(--red)}
.empty{padding:20px 14px;color:var(--dim);font-size:14px}
.tabbar{position:fixed;left:0;right:0;bottom:0;z-index:10;display:flex;gap:8px;
padding:10px 16px calc(10px + env(safe-area-inset-bottom));
background:rgba(11,12,14,.86);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
border-top:1px solid var(--line)}
.tabbar a{flex:1;display:flex;align-items:center;justify-content:center;min-height:44px;
border-radius:12px;color:var(--dim);text-decoration:none;font-size:15px;font-weight:600;
background:var(--card);border:1px solid var(--line)}
.tabbar a.active{color:#0b0c0e;background:var(--text);border-color:var(--text)}
.tabbar a:active{opacity:.75}
footer{margin-top:20px;color:var(--dim);font-size:12px;text-align:center}
@media (min-width:721px){ main{padding-top:24px} .topbar{padding-inline:24px} }
</style></head><body>
<div class="topbar"><h1>Martin Luk Scanner</h1>
<span class="when">${esc(data.asOf.slice(5, 16).replace("T", " "))} UTC</span></div>
<main>
<section class="health">
  <div class="line"><span class="regime ${regimeCls}">${regimeText}</span>
  <span class="note">${esc(h.regime)}${h.reasons.length > 1 ? " · " + esc(h.reasons.slice(1).join(" · ")) : ""}</span></div>
  <div class="bar"><i class="l" style="width:${pct(h.LEADING)}%"></i><i class="m" style="width:${pct(h.MEDIOCRE)}%"></i><i class="g" style="width:${pct(h.LAGGING)}%"></i></div>
  <div class="counts"><span>Leading <b>${h.LEADING}</b></span><span>Mediocre <b>${h.MEDIOCRE}</b></span><span>Lagging <b>${h.LAGGING}</b></span></div>
</section>
<h2>Signals · ${data.signals.length}</h2>
<div class="list" role="table" aria-label="Signals">${sigRows || '<div class="empty">今日无触发信号 — 没有形态就不交易。</div>'}</div>
<h2>Watchlist</h2>
<div class="list" role="table" aria-label="Watchlist">${rows}</div>
<footer>Scanner only, not financial advice</footer>
</main>
<nav class="tabbar">
  <a href="/?market=cn" class="${isCn ? "active" : ""}">A股</a>
  <a href="/?market=us" class="${isCn ? "" : "active"}">美股</a>
  <a href="/api/scan?market=${isCn ? "cn" : "us"}">JSON</a>
</nav>
</body></html>`;
}


export default {
  async fetch(request) {
    try { return await handle(request); }
    catch (e) { return new Response(`error: ${e.stack || e.message}`, { status: 502,
      headers: { "cache-control": "no-store" } }); }
  },
};

async function handle(request) {
    const url = new URL(request.url);
    const market = (url.searchParams.get("market") || "cn").toLowerCase();
    const tickers = (url.searchParams.get("tickers") || DEFAULT_TICKERS.join(","))
      .split(",").map(s => s.trim().toUpperCase()).filter(Boolean).slice(0, 60);
    const codes = (url.searchParams.get("codes") || "")
      .split(",").map(s => s.trim()).filter(Boolean).slice(0, 40);
    const capital = Number(url.searchParams.get("capital")) || (market === "cn" ? 500000 : 100000);
    // Edge cache only (2 min) to absorb repeat scans; browsers always
    // revalidate so design updates show immediately. Bump CACHE_V on
    // every UI change to drop stale edge copies.
    const CACHE_V = "v6";
    const cache = caches.default;
    const cacheKey = new Request(
      `${url.origin}${url.pathname}${url.search}${url.search ? "&" : "?"}__cv=${CACHE_V}`, request);
    const hit = await cache.match(cacheKey);
    if (hit) return hit;
    let data;
    try {
      data = market === "cn" ? await scanCn(capital, codes.length ? codes : null) : await scan(tickers, capital);
    } catch (e) {
      return new Response(`scan failed: ${e.message}`, { status: 502,
        headers: { "cache-control": "no-store" } });
    }
    const res = url.pathname === "/api/scan"
      ? Response.json(data)
      : new Response(renderHtml(data), { headers: { "content-type": "text/html; charset=utf-8" } });
    res.headers.set("cache-control", "public, max-age=120, must-revalidate");
    await cache.put(cacheKey, res.clone());
    return res;
}
