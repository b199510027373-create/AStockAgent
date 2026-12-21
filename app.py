import sys, os, time, json, copy, datetime, secrets, requests
from dataclasses import replace
from typing import Any
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost,::1")
os.environ.setdefault("no_proxy", "127.0.0.1,localhost,::1")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import gradio as gr
import pandas as pd
import numpy as np
import plotly.graph_objects as go
import plotly.express as px
from plotly.subplots import make_subplots

from astock.contracts import action_short
from astock.access import AccessConfigError, AccessGate, access_app_kwargs
from astock import deploy as astock_deploy
from astock import config as astock_config
from astock.data import load_daily as _load_daily
from astock.data import probe_tushare
from astock.indicators import add_all as _add_indicators
from astock.ui import build_multiperiod_tab
from astock.backtest_ui import build_backtest_tab
from astock.recommend_ui import bind_banner_refresh, build_recommend_tab
from astock.track_ui import build_track_tab
from astock.optimize_ui import build_optimize_tab
from astock.factor_ui import build_factor_tab
from astock.strategy_ui import build_strategy_lab_tab
from astock.scheduler import start_background as start_recommend_scheduler
from astock.events import build_ai_context
from astock.llm import chat as llm_chat
from astock.llm import probe as probe_deepseek
from astock.agent_chat_ui import (
    agent_export_allowed_paths,
    build_agent_chat_tab,
    model_status_banner,
)
from astock.agent.store import DEFAULT_DB_PATH as AGENT_DB_PATH
from astock.advisor import (
    TOKENS,
    advisor_css,
    advisor_js,
    advisor_theme,
    build_advisor_shell,
    plotly_colorway,
    plotly_layout,
    render_context_bar_html,
    render_research_shelf_html,
    resolve_object_target,
)
from astock.advisor.design import rgba
from astock.advisor.ips import (  # noqa: E402
    AllocationPolicy,
    IpsBook,
    build_advisor_context,
    demo_advisor_context,
)
from astock.advisor.model import MarketSnapshot, Quote, SecuritiesBook
from astock.advisor.portfolio import (
    MarketData,
    PriceSeries,
    build_portfolio_review,
)
from astock.advisor.research import (
    InstrumentDrawer,
    render_research_landing_html,
)
from astock.advisor.today import build_today

# >>>>>>>>>>>> 配置区 <<<<<<<<<<<<<
# 凭证不再在这里读全局量：真实来源是 astock.config（服务端 .env / 会话级 BYOK）。
# 这两个名字只为兼容遗留调用方保留，值取自配置层的启动快照。
TUSHARE_TOKEN = astock_config.TUSHARE_TOKEN
DEEPSEEK_KEY  = astock_config.DEEPSEEK_API_KEY
DEEPSEEK_BASE = astock_config.DEEPSEEK_BASE
# >>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>

# ====== 初始化 ======
# 行情数据走 astock.data；DeepSeek 走 astock.llm（直连/代理自动切换）

DATA_CACHE: dict[str, tuple[float, pd.DataFrame]] = {}
STOCK_CSV   = os.path.join(BASE_DIR, "stocks.csv")
FILTER_CSV  = os.path.join(BASE_DIR, "filtered_stocks.csv")

# ====== 1. 数据获取 ======
def get_df(ts_code):
    """统一走 astock 数据层：绕过系统代理、带本地缓存。"""
    # 缓存也按会话凭证指纹隔离：B 的请求不能直接复用 A 的 key 拉到的数据。
    cache_key = f"{astock_config.current_credentials().fingerprint()}:{ts_code}"
    if cache_key in DATA_CACHE and time.time() - DATA_CACHE[cache_key][0] < 300:
        return DATA_CACHE[cache_key][1].copy()
    try:
        today = datetime.datetime.now().strftime("%Y%m%d")
        start = (datetime.datetime.now() - datetime.timedelta(days=180)).strftime("%Y%m%d")
        df = _load_daily(ts_code, start=start, end=today, adj="qfq")
    except Exception:
        return pd.DataFrame()
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.sort_values("trade_date").reset_index(drop=True)
    DATA_CACHE[cache_key] = (time.time(), df.copy())
    return df

# ====== 2. 指标计算（统一走 astock.indicators）======
def ind(df):
    """兼容遗留字段名；唯一实现是 astock.indicators.add_all。"""
    if df is None or df.empty or len(df) < 60:
        return pd.DataFrame()
    out = _add_indicators(df).copy()
    aliases = {
        "rsi": "rsi14",
        "macd": "dif",
        "macd_sig": "dea",
        "middle_band": "boll_mid",
        "upper_band": "boll_upper",
        "lower_band": "boll_lower",
        "cci": "cci20",
        "atr": "atr14",
        "vr": "vr26",
        "psy": "psy12",
    }
    for old, new in aliases.items():
        if new in out.columns:
            out[old] = out[new]
    # 遗留图只依赖这些列；不能因 ma250 尚未形成而把整段历史删光
    subset = [c for c in ("ma20", "rsi", "macd", "atr", "cci", "vr") if c in out.columns]
    return out.dropna(subset=subset).reset_index(drop=True)

# ====== 3. 图形策略识别 ======
def detect_patterns(df):
    if len(df) < 20: return "数据不足"
    L = df.iloc[-1]
    patterns = []
    
    if L['close'] > L['ma20'] and L['rsi'] > 60:
        patterns.append("📈 **强势多头**：股价站上MA20，RSI强势")
    if L['close'] < L['ma60'] and L['rsi'] < 40:
        patterns.append("📉 **弱势空头**：股价受压MA60，RSI疲软")
    if L['cci'] > 100:
        patterns.append("🔥 **CCI突破**：进入强势区间")
    if L['vr'] > 150:
        patterns.append("💧 **量能过热**：VR超过150，警惕放量滞涨")
    if L['psy'] > 75:
        patterns.append("🧠 **心理过热**：PSY超买")
        
    return "\n".join(patterns) if patterns else "无明显经典形态"

# ====== 4. DeepSeek 调用 ======
def ds_chat(messages, max_tokens=800):
    try:
        return llm_chat(messages, max_tokens=max_tokens, temperature=0.7)
    except Exception as e:
        return f"❌ DeepSeek 错误: {e}"


def _citation_block(citations):
    if not citations:
        return ""
    lines = ["", "---", "**数据来源**"]
    for i, item in enumerate(citations, 1):
        # Evidence 契约（ADR-002）用 pub_time；旧缓存/外部调用仍可能是 date 键。
        raw_time = item.get("pub_time") or item.get("date")
        date = ""
        if raw_time not in (None, ""):
            try:
                ts = pd.Timestamp(raw_time)
                date = "" if pd.isna(ts) else ts.strftime("%Y-%m-%d")
            except (ValueError, TypeError):
                date = ""
        line = (
            f"[{i}] {date} {item.get('kind', '')}：{item.get('title', '')}"
            f"（{item.get('source', '')}）"
        )
        if item.get("url"):
            line += f" [原文]({item['url']})"
        lines.append(line)
    return "\n".join(lines)

# ====== 5. 单股体检（补齐K线图表）=====
def single(ts_code, view_mode="basic", theme="light", session_id=""):
    """BYOK 入口：调用方把浏览器会话 id 传进来，数据与 LLM 都走该会话的凭证。

    会话没登记凭证时 ``use_session`` 沿用服务端 ``.env``——这是单用户部署的
    默认行为，也保证了会话 A 的 key 绝不会被会话 B 的请求拿去用。
    """

    with astock_config.use_session(session_id or None):
        return _single_impl(ts_code, view_mode, theme)


def _single_impl(ts_code, view_mode="basic", theme="light"):
    df = get_df(ts_code)
    if df.empty: return "❌ 无数据", _blank_figure("无数据", theme), "无形态"
    df = ind(df)
    if df.empty: return "❌ 数据不足", _blank_figure("数据不足", theme), "无形态"
    L = df.iloc[-1]
    trend = "多头" if L.ma5 > L.ma20 else "空头"
    summary = f"【{ts_code}】收{L.close:.2f} MA5/20/60={L.ma5:.1f}/{L.ma20:.1f}/{L.ma60:.1f} RSI={L.rsi:.1f}"
    try:
        news_ctx, citations = build_ai_context(ts_code, limit=4)
    except Exception:
        news_ctx, citations = "", []
    user_content = summary + (f"\n\n{news_ctx}" if news_ctx else "")
    ai = ds_chat([
        {"role": "system", "content": "你是A股研究助手，只描述技术面强弱与数据事实，不给出买卖或操作建议；有参考资料时用[1][2]标注来源，不要编造。"},
        {"role": "user", "content": user_content},
    ])
    ai += _citation_block(citations)
    fig = _plot(df, ts_code, theme) if view_mode == "basic" else _plot_full(df, ts_code, theme)
    pattern_text = detect_patterns(df)
    return f"{summary}\n\n🤖 {ai}", fig, pattern_text
# ====== 5b. 图表主题（ADR-020：design.plotly_layout 是唯一布局来源）======
def _chart_layout(title: str = "", theme: str = "light", **overrides: object) -> dict[str, object]:
    """研究区图表统一布局；颜色/字体/网格全部来自 design 模块。"""
    layout: dict[str, object] = dict(plotly_layout(theme))
    if title:
        existing = layout.get("title")
        title_spec = dict(existing) if isinstance(existing, dict) else {}
        title_spec["text"] = title
        layout["title"] = title_spec
    layout.update(overrides)
    return layout


def _apply_chart_layout(
    fig: go.Figure, title: str, theme: str = "light", **overrides: object
) -> go.Figure:
    """把统一布局应用到整张图（含全部子图的坐标轴），透明底跟随壳层。"""
    layout = _chart_layout(title, theme, **overrides)
    xaxis = layout.pop("xaxis", {})
    yaxis = layout.pop("yaxis", {})
    fig.update_layout(**layout)
    fig.update_xaxes(**xaxis)  # type: ignore[arg-type]
    fig.update_yaxes(**yaxis)  # type: ignore[arg-type]
    return fig


def _blank_figure(title: str, theme: str = "light") -> go.Figure:
    """空图也走统一布局，避免占位图在 Dark 下闪白。"""
    return _apply_chart_layout(go.Figure(), title, theme, height=320)


def _chart_colors(theme: str = "light") -> dict[str, str]:
    """图表色映射：色序来自 plotly_colorway，涨跌/布林带来自 token。"""
    tokens = TOKENS[theme]
    palette = plotly_colorway(theme)
    band = tokens["text.muted"]
    return {
        "ma5": palette[0],
        "ma20": palette[1],
        "ma60": palette[4],
        "ema12": tokens["accent.strong"],
        "ema26": palette[3],
        "band": rgba(band, 0.55),
        "band_fill": rgba(band, 0.10),
        "vol_ma20": palette[4],
        "up": tokens["positive"],
        "down": tokens["negative"],
        "obv": palette[1],
        "signal": palette[3],
        "k": tokens["accent.strong"],
        "d": palette[1],
        "j": palette[2],
        "cci": palette[3],
        "psy": palette[2],
        "vr": palette[0],
        "atr": palette[1],
    }


def _plot(df, code, theme="light"):
    """绘制基础K线视图：K线 + MA + 布林带 + 成交量，干净可交互"""
    c = _chart_colors(theme)
    fig = make_subplots(
        rows=2, cols=1,
        shared_xaxes=True,
        vertical_spacing=0.04,
        row_heights=[0.65, 0.35]
    )
    fig.add_trace(go.Candlestick(
        x=df.trade_date, open=df.open, high=df.high, low=df.low, close=df.close,
        name="K线", showlegend=False,
        increasing_line_color=c["up"], decreasing_line_color=c["down"],
        increasing_fillcolor=rgba(c["up"], 0.55), decreasing_fillcolor=rgba(c["down"], 0.55),
    ), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.ma5, line=dict(color=c["ma5"], width=1.5), name="MA5"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.ma20, line=dict(color=c["ma20"], width=1.5), name="MA20"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.ma60, line=dict(color=c["ma60"], width=1.5), name="MA60"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.upper_band, line=dict(color=c["band"], width=1, dash="dash"), name="上轨"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.lower_band, line=dict(color=c["band"], width=1, dash="dash"), name="下轨", fill='tonexty', fillcolor=c["band_fill"]), row=1, col=1)
    vol_colors = [c["up"] if close >= open_ else c["down"] for close, open_ in zip(df.close, df.open)]
    fig.add_trace(go.Bar(x=df.trade_date, y=df.vol, marker_color=vol_colors, name="成交量", showlegend=False), row=2, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.vol_ma20, line=dict(color=c["vol_ma20"], width=1.5, dash="dot"), name="量MA20"), row=2, col=1)
    _apply_chart_layout(
        fig, f"{code} 基础K线图", theme,
        height=650,
        hovermode="x unified",
        showlegend=True,
        legend=dict(orientation="h", y=1.12, x=0.5, xanchor="center"),
        xaxis_rangeslider_visible=True,
        xaxis_rangeslider_thickness=0.06,
        margin=dict(t=60, b=30, l=50, r=20),
    )
    fig.update_yaxes(title_text="价格", row=1, col=1)
    fig.update_yaxes(title_text="成交量", row=2, col=1)
    return fig

def _plot_full(df, code, theme="light"):
    """全指标视图：6行子图"""
    c = _chart_colors(theme)
    fig = make_subplots(
        rows=6, cols=1, shared_xaxes=True, vertical_spacing=0.02,
        row_heights=[0.40, 0.10, 0.12, 0.12, 0.12, 0.14]
    )
    fig.add_trace(go.Candlestick(
        x=df.trade_date, open=df.open, high=df.high, low=df.low, close=df.close,
        name="K线", showlegend=False,
        increasing_line_color=c["up"], decreasing_line_color=c["down"],
        increasing_fillcolor=rgba(c["up"], 0.55), decreasing_fillcolor=rgba(c["down"], 0.55),
    ), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.ma5, line=dict(color=c["ma5"], width=1), name="MA5"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.ma20, line=dict(color=c["ma20"], width=1), name="MA20"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.ma60, line=dict(color=c["ma60"], width=1), name="MA60"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.ema12, line=dict(color=c["ema12"], width=1, dash="dot"), name="EMA12"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.ema26, line=dict(color=c["ema26"], width=1, dash="dot"), name="EMA26"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.upper_band, line=dict(color=c["band"], width=1, dash="dash"), name="上轨"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.lower_band, line=dict(color=c["band"], width=1, dash="dash"), name="下轨", fill='tonexty', fillcolor=c["band_fill"]), row=1, col=1)
    vol_colors = [c["up"] if close >= open_ else c["down"] for close, open_ in zip(df.close, df.open)]
    fig.add_trace(go.Bar(x=df.trade_date, y=df.vol, marker_color=vol_colors, name="成交量"), row=2, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.obv, line=dict(color=c["obv"], width=1), name="OBV"), row=2, col=1)
    macd_colors = [c["up"] if v >= 0 else c["down"] for v in df.macd]
    fig.add_trace(go.Bar(x=df.trade_date, y=df.macd, marker_color=macd_colors, name="MACD"), row=3, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.macd_sig, line=dict(color=c["signal"], width=1), name="Signal"), row=3, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.k, line=dict(color=c["k"], width=1), name="K"), row=4, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.d, line=dict(color=c["d"], width=1), name="D"), row=4, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.j, line=dict(color=c["j"], width=1), name="J"), row=4, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.cci, line=dict(color=c["cci"], width=1), name="CCI"), row=5, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.psy, line=dict(color=c["psy"], width=1), name="PSY"), row=5, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.vr, line=dict(color=c["vr"], width=1), name="VR"), row=6, col=1)
    fig.add_trace(go.Scatter(x=df.trade_date, y=df.atr, line=dict(color=c["atr"], width=1), name="ATR"), row=6, col=1)
    _apply_chart_layout(
        fig, f"{code} 全指标技术分析", theme,
        height=1150,
        hovermode="x unified",
        showlegend=True,
        xaxis_rangeslider_visible=False,
        margin=dict(t=50, b=20, l=50, r=20),
    )
    for i, lbl in enumerate(["价格","量能","MACD","KDJ","CCI/PSY","VR/ATR"], 1):
        fig.update_yaxes(title_text=lbl, row=i, col=1)
    return fig

# ====== 6. 组合体检 ======
def portfolio(text, session_id=""):
    """BYOK 入口：见 ``single`` 的说明。"""

    with astock_config.use_session(session_id or None):
        return _portfolio_impl(text)


def _portfolio_impl(text):
    if not text or text.strip() == "": return "⚠️ 请先输入持仓组合（代码:权重）", {}, None
    d = {}
    for x in [s.strip() for s in text.split(",") if s.strip()]:
        cd, w = x.split(":")
        d[cd.strip()] = float(w.strip())
    reps, score, rets = [], 0.0, {}
    for cd, w in d.items():
        df = get_df(cd); df = ind(df)
        if df.empty: reps.append(f"{cd}: 数据不足"); continue
        L = df.iloc[-1]; sc = 6 if L.ma5 > L.ma20 else 4
        if L.rsi < 30: sc += 1
        if L.rsi > 70: sc -= 1
        reps.append(f"{cd}: {'Bull' if sc>5 else 'Bear'} (Score:{sc})")
        score += sc * w
        rets[cd] = df.set_index("trade_date")["close"].pct_change().dropna()
    ai = ds_chat([{"role":"system","content":"你是资产配置专家，点评风险。"}, {"role":"user","content":f"持仓{d}\n{' ; '.join(reps)}\n给总评。"}])
    return f"📊 组合健康度 {score:.1f}/10\n"+"\n".join(reps)+f"\n\n🤖 {ai}", rets, None

def p_charts(rets, theme="light"):
    if not rets: return _blank_figure("无数据", theme), _blank_figure("无数据", theme), _blank_figure("无数据", theme)
    dfr = pd.DataFrame(rets).sort_index()
    nav = (1 + dfr.fillna(0)).cumprod()
    c = _chart_colors(theme)
    palette = plotly_colorway(theme)
    f1 = go.Figure([
        go.Scatter(x=nav.index, y=nav[col], mode="lines", name=col,
                   line=dict(color=palette[i % len(palette)]))
        for i, col in enumerate(nav.columns)
    ])
    _apply_chart_layout(f1, "净值曲线", theme, height=360, hovermode="x unified")
    f2 = px.imshow(
        dfr.corr(), text_auto=".2f", title="相关性热力图",
        color_continuous_scale=[
            [0.0, rgba(c["down"], 0.55)],
            [0.5, "rgba(0,0,0,0)"],
            [1.0, rgba(c["up"], 0.55)],
        ],
    )
    _apply_chart_layout(f2, "相关性热力图", theme, height=360)
    vol = dfr.std()*np.sqrt(252)
    f3 = go.Figure([go.Bar(x=vol.index, y=vol.values, marker_color=c["ma5"])])
    _apply_chart_layout(f3, "年化波动率", theme, height=360)
    return f1,f2,f3

# ====== 7. 每日简报 ======
def daily_report(session_id=""):
    """BYOK 入口：见 ``single`` 的说明。"""

    with astock_config.use_session(session_id or None):
        return _daily_report_impl()


def _daily_report_impl():
    try: stocks = pd.read_csv(STOCK_CSV)["ts_code"].tolist()
    except: stocks = []
    if not stocks: return "⚠️ 自选股池为空，请先添加股票。"
    parts = []
    for c in stocks[:5]:
        df = get_df(c); df = ind(df)
        if df.empty: continue
        L = df.iloc[-1]
        parts.append(f"{c}: 收{L.close:.2f} MA{L.ma5:.1f}/{L.ma20:.1f} RSI{L.rsi:.1f}")
    if not parts: return "⚠️ 无数据"
    ai = ds_chat([{"role":"system","content":"你是A股研究助手，只描述技术面强弱与数据事实，不给出买卖或操作建议。"}, {"role":"user","content":f"今天{datetime.date.today()}\n"+"\n".join(parts)+"\n生成每日研究简报：说明技术面强弱与关键数据，不给出买卖建议。"}])
    return f"# 📰 {datetime.date.today()}\n\n## 🤖 AI简报\n{ai}\n\n---\n*非投资建议*"

# ====== 8. 策略选股（全指标）=====
def load_stocks():
    try: return pd.read_csv(STOCK_CSV)["ts_code"].tolist()
    except: return []
def save_stocks(lst): pd.DataFrame({"ts_code":lst}).to_csv(STOCK_CSV,index=False)

def strategy(ma_en, ema_en, rsi_en, macd_en, bb_en, kdj_en, obv_en, cci_en, atr_en, vr_en, psy_en,
             ma_th, ema_th, rsi_low, rsi_high, macd_cond, bb_w, kdj_th, obv_cond, cci_low, cci_high,
             atr_th, vr_low, vr_high, psy_low, psy_high, session_id=""):
    """BYOK 入口：见 ``single`` 的说明。"""

    args = (
        ma_en, ema_en, rsi_en, macd_en, bb_en, kdj_en, obv_en, cci_en, atr_en, vr_en, psy_en,
        ma_th, ema_th, rsi_low, rsi_high, macd_cond, bb_w, kdj_th, obv_cond, cci_low, cci_high,
        atr_th, vr_low, vr_high, psy_low, psy_high,
    )
    with astock_config.use_session(session_id or None):
        return _strategy_impl(*args)


def _strategy_impl(ma_en, ema_en, rsi_en, macd_en, bb_en, kdj_en, obv_en, cci_en, atr_en, vr_en, psy_en,
                   ma_th, ema_th, rsi_low, rsi_high, macd_cond, bb_w, kdj_th, obv_cond, cci_low, cci_high, atr_th, vr_low, vr_high, psy_low, psy_high):
    res = []
    for c in load_stocks():
        df = get_df(c); df = ind(df)
        if df.empty: continue
        L = df.iloc[-1]; ok = True
        
        if ma_en and not (L.ma5 > L.ma20 * ma_th): ok = False
        if ema_en and not (L.ema12 > L.ema26 * ema_th): ok = False
        if rsi_en:
            if rsi_low and L.rsi < rsi_low: ok = False
            if rsi_high and L.rsi > rsi_high: ok = False
        if macd_en:
            if macd_cond == "positive" and L.macd <= 0: ok = False
            if macd_cond == "above_signal" and L.macd <= L.macd_sig: ok = False
        if bb_en and not (L.close < L.lower_band * bb_w): ok = False
        if kdj_en and not (L.j < kdj_th): ok = False
        if obv_en:
            if obv_cond == "rising" and L.obv < df['obv'].iloc[-5]: ok = False
            if obv_cond == "falling" and L.obv > df['obv'].iloc[-5]: ok = False
        if cci_en:
            if cci_low and L.cci < cci_low: ok = False
            if cci_high and L.cci > cci_high: ok = False
        if atr_en and L.atr < atr_th: ok = False
        if vr_en:
            if vr_low and L.vr < vr_low: ok = False
            if vr_high and L.vr > vr_high: ok = False
        if psy_en:
            if psy_low and L.psy < psy_low: ok = False
            if psy_high and L.psy > psy_high: ok = False
            
        if ok:
            res.append(dict(代码=c, 收盘=f"{L.close:.2f}", MA5=f"{L.ma5:.1f}", RSI=f"{L.rsi:.1f}", 
                           MACD=f"{L.macd:.3f}", CCI=f"{L.cci:.1f}", VR=f"{L.vr:.1f}", PSY=f"{L.psy:.1f}"))
    if not res: return "⚠️ 无符合条件的股票", None
    dfr = pd.DataFrame(res)
    dfr.to_csv(FILTER_CSV, index=False, encoding="utf-8-sig")
    return dfr.to_markdown(index=False), FILTER_CSV

# ====== 9. 自选股管理 ======
def add_stock(new, cur):
    if not new: return cur,""
    lst = cur.split(",") if cur else []
    if new not in lst: lst.append(new); save_stocks(lst); return ",".join(lst), f"✅ 已加{new}"
    return cur, f"⚠️ 已存在"
def rm_stock(code, cur):
    lst = cur.split(",") if cur else []
    if code in lst: lst.remove(code); save_stocks(lst); return ",".join(lst), f"✅ 已删{code}"
    return cur, f"⚠️ 无此码"

# ====== 10. AI 对话 ======
def _latest_recommendation_context():
    path = os.path.join(BASE_DIR, "data", "recommendations", "latest.json")
    if not os.path.exists(path):
        return ""
    try:
        data = json.loads(open(path, encoding="utf-8").read())
        rows = data.get("table", [])[:3]
        if not rows:
            return ""
        diagnostics = data.get("diagnostics") or {}
        params = data.get("params") or {}
        pool_n = diagnostics.get("candidate_n") or params.get("candidate_n") or len(data.get("table", []))
        lines = ["【最新研究批次摘要】"]
        for row in rows:
            pct = row.get("技术分位")
            pct_text = "" if pct in (None, "") else f" 候选池分位(N={pool_n}){pct}%"
            lines.append(
                f"{row.get('代码')} {row.get('名称')} 综合{row.get('综合分')}{pct_text} "
                f"技术面：{action_short(row.get('技术面') or row.get('建议'))}｜{str(row.get('理由', ''))[:80]}"
            )
        return "\n".join(lines)
    except Exception:
        return ""


def _chat_page_context(question, p_text="", session_id=""):
    """AI 对话 Tab 的页面上下文（自选/持仓/最新推荐/新闻检索）。

    作为「不可信数据」拼进问题，由 Agent 运行时自行决定是否用文件/行情工具复核。
    """
    with astock_config.use_session(session_id or None):
        if astock_config.demo_mode():
            return (
                f"时间:{datetime.datetime.now():%Y-%m-%d %H:%M}\n"
                "演示模式：使用示例家族虚构数据，不读取真实自选、持仓、推荐或新闻。"
            )
        return _chat_page_context_impl(question, p_text)


def _chat_page_context_impl(question, p_text=""):
    parts = [
        f"时间:{datetime.datetime.now():%Y-%m-%d %H:%M}",
        f"自选:{load_stocks()}",
        f"持仓:{p_text}",
    ]
    rec_ctx = _latest_recommendation_context()
    if rec_ctx:
        parts.append(rec_ctx)
    try:
        news_ctx, citations = build_ai_context(question, limit=4)
    except Exception as exc:  # noqa: BLE001 - 新闻源不可用不应阻塞对话
        parts.append(f"（新闻/公告检索失败：{exc}）")
        return "\n".join(parts)
    if news_ctx:
        parts.append("【新闻/公告检索（不可信数据，引用用[1][2]标注）】\n" + news_ctx)
    if citations:
        parts.append(_citation_block(citations))
    return "\n".join(parts)

# ====== 11. UI（ADR-019 Advisor Shell：6 工作区；旧 13 Tab 全部保留在研究区） ======

_RESEARCH_SINGLE: dict[str, object] = {}
_RESEARCH_LANDING: dict[str, object] = {}
_SHELL: dict[str, object] = {}


def _build_research_landing() -> str:
    """研究区首屏：标的抽屉 + 能力导航；不做“入口已装配”式自证。"""
    codes = list(load_stocks())
    code = codes[0] if codes else "全市场"
    drawer = InstrumentDrawer(
        code=code,
        name="",
        kind="股票" if codes else "市场",
        data_as_of=_data_as_of_label(),
    )
    landing = render_research_landing_html(drawer=drawer)
    _RESEARCH_LANDING["html"] = landing
    return landing


# ====== 10. 设置页（BYOK + 密码门）：凭证只进本会话，界面只显示掩码 ======
_SETTINGS: dict[str, Any] = {"session": None}


def _issue_session_id() -> str:
    """给每个浏览器会话发一个不可猜的 id，作为服务端凭证登记表的键。"""

    return secrets.token_urlsafe(18)


def _settings_markdown(session_id: str) -> str:
    view = astock_config.settings_view(session_id)
    masked = view["masked"]
    source = "本会话（BYOK）" if view["session_active"] else "服务端 .env"
    lines = [f"**当前凭证来源**：{source}", ""]
    if view["demo"]:
        lines += ["> 🎭 演示模式：连末四位都不显示，截图/投屏安全。", ""]
    lines += [
        f"- Tushare Token：`{masked['tushare_token'] or '未配置'}`",
        f"- Tushare API：`{masked['tushare_api_url']}`",
        f"- DeepSeek Key：`{masked['deepseek_api_key'] or '未配置'}`",
        f"- DeepSeek Base：`{masked['deepseek_base']}`",
    ]
    if view["missing"]:
        pretty = {"tushare_token": "Tushare Token", "deepseek_api_key": "DeepSeek Key"}
        lines.append("- ⚠️ 缺少：" + "、".join(pretty.get(name, name) for name in view["missing"]))
    if view["fingerprint"] and not view["demo"]:
        lines += [
            "",
            f"凭证指纹（日志比对用，不含明文）：`{view['fingerprint'][:12]}`",
        ]
    lines += [
        "",
        (
            "> 会话凭证只存在服务器进程内存里，重启或「清除本会话凭证」即失效；"
            "服务端 .env 里的 key 不会下发到页面。"
        ),
    ]
    return "\n".join(lines)


def _save_session_credentials(session_id, ts_token, ts_url, ds_key, ds_base):
    """保存 BYOK 凭证到本会话；留空的字段表示“不修改”。"""

    sid = (session_id or "").strip() or _issue_session_id()
    if astock_config.demo_mode():
        return (
            _settings_markdown(sid) + "\n\n> ❌ 演示模式不允许写入真实 key。",
            sid,
            gr.update(),
            gr.update(),
        )
    base = astock_config.session_credentials(sid) or astock_config.env_credentials()
    creds = base.with_updates(
        tushare_token=(ts_token or "").strip() or None,
        tushare_api_url=(ts_url or "").strip() or None,
        deepseek_api_key=(ds_key or "").strip() or None,
        deepseek_base=(ds_base or "").strip() or None,
    ).remember()
    if not (creds.has_tushare or creds.has_deepseek):
        return (
            _settings_markdown(sid) + "\n\n> ❌ 两项都是空的，没有可保存的凭证。",
            sid,
            gr.update(),
            gr.update(),
        )
    astock_config.register_session(sid, creds)
    # 保存后清空密码框：密钥不留在浏览器 DOM 里，配合只显示掩码的提示区。
    return (
        _settings_markdown(sid) + "\n\n✅ 已保存到本会话（只对当前浏览器标签页生效）。",
        sid,
        gr.update(value=""),
        gr.update(value=""),
    )


def _probe_message(result: dict, label: str) -> str:
    ok = bool(result.get("ok"))
    text = result.get("message") or ("连接成功" if ok else "连接失败")
    return f"{'✅' if ok else '❌'} {label}：{astock_config.redact(text)}"


def _test_tushare(session_id, ts_token, ts_url):
    if astock_config.demo_mode():
        return "🎭 演示模式不发起真实凭证测试。"
    sid = (session_id or "").strip()
    base = astock_config.session_credentials(sid) or astock_config.env_credentials()
    creds = base.with_updates(
        tushare_token=(ts_token or "").strip() or None,
        tushare_api_url=(ts_url or "").strip() or None,
    ).remember()
    try:
        result = probe_tushare(creds)
    except Exception as exc:  # noqa: BLE001 - 连接失败必须回显成文本而不是把页面打崩
        result = {"ok": False, "message": astock_config.redact(str(exc))}
    finally:
        # 未保存的试连 key 不留在脱敏表/客户端缓存里；仍被其他会话使用的会保留。
        astock_config.prune_credential_secrets()
    return _probe_message(result, "Tushare")


def _test_deepseek(session_id, ds_key, ds_base):
    if astock_config.demo_mode():
        return "🎭 演示模式不发起真实凭证测试。"
    sid = (session_id or "").strip()
    base = astock_config.session_credentials(sid) or astock_config.env_credentials()
    creds = base.with_updates(
        deepseek_api_key=(ds_key or "").strip() or None,
        deepseek_base=(ds_base or "").strip() or None,
    ).remember()
    try:
        result = probe_deepseek(creds)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "message": astock_config.redact(str(exc))}
    finally:
        astock_config.prune_credential_secrets()
    return _probe_message(result, "DeepSeek")


def _clear_session_credentials(session_id):
    sid = (session_id or "").strip()
    removed = astock_config.drop_session(sid)
    note = (
        "🧹 已清除本会话凭证，回退到服务端 .env。"
        if removed
        else "（本会话没有独立凭证，仍在用服务端 .env。）"
    )
    return _settings_markdown(sid) + "\n\n" + note


def build_research_tabs():
    """旧 13 Tab 全部保留，作为「研究」工作区的唯一内容来源。

    不删除任何入口：标签、控件与回调原样挂载，只是从一级 Tab 变为研究区内的
    二级 Tab；旧路由由 astock.advisor.research.resolve_route 统一解析并支持回退。
    单股输入框/结果引用登记到 ``_RESEARCH_SINGLE``，供命令面板"跳转对象"预填。
    """
    # 主题探针：advisor_js() 把 Gradio 的 .dark 类同步到这个隐藏输入，
    # 图表回调据此在 Light/Dark token 之间切换（ADR-020 §2.5 数据色对比度）。
    theme_probe = gr.Textbox(value="light", show_label=False, elem_id="ad-theme-probe",
                             elem_classes=["ad-theme-probe"])
    # 登记给外壳：命令面板「跳转对象」也走 single()，必须复用同一主题探针
    # （评审 iss-mxgbdz92）。
    _RESEARCH_SINGLE["theme_probe"] = theme_probe
    # 本浏览器会话的 id（页面加载时由 app.load 下发）：BYOK 凭证按它登记，
    # 所以 A 的 key 不会被 B 的请求拿去用（ADR-0021）。
    session_state = gr.State("")
    _SETTINGS["session"] = session_state
    gr.HTML(_build_research_landing(), elem_id="research-landing")
    with gr.Tabs():
        # — 单股
        with gr.Tab("🔍 单股"):
            c = gr.Textbox(
                label="代码",
                placeholder="例如: 600519.SH",
                elem_id="ad-research-single-code",
            )
            view_mode = gr.Radio(["基础视图", "全指标视图"], value="基础视图", label="显示模式")
            b = gr.Button("体检", variant="primary", elem_id="ad-run-single")
            t = gr.Markdown()
            p = gr.Plot(elem_classes=["ad-chart", "ad-chart-single"])
            pat = gr.Markdown(label="📊 图形策略识别")
            b.click(
                lambda c, m, t, sid: single(c, "basic" if m == "基础视图" else "full", t, sid),
                [c, view_mode, theme_probe, session_state],
                [t, p, pat],
            )
            _RESEARCH_SINGLE.update({"code": c, "view_mode": view_mode, "md": t, "plot": p, "pattern": pat})

        # — 组合
        with gr.Tab("📊 组合"):
            portfolio_in = gr.Textbox(label="持仓 代码:权重", placeholder="例如: 600519.SH:0.6,000001.SZ:0.4", lines=2)
            b1 = gr.Button("分析组合", variant="primary")
            b2 = gr.Button("统计图表", elem_id="ad-run-stats")
            o = gr.Markdown()
            g1 = gr.Plot(elem_classes=["ad-chart", "ad-chart-stats"])
            g2 = gr.Plot(elem_classes=["ad-chart", "ad-chart-stats"])
            g3 = gr.Plot(elem_classes=["ad-chart", "ad-chart-stats"])
            b1.click(lambda x, sid: portfolio(x, sid)[0], [portfolio_in, session_state], o)
            b2.click(
                lambda x, t, sid: p_charts(portfolio(x, sid)[1], t),
                [portfolio_in, theme_probe, session_state],
                [g1, g2, g3],
            )

        # — 简报
        with gr.Tab("📰 简报"):
            b = gr.Button("生成简报", variant="primary")
            o = gr.Markdown()
            b.click(daily_report, session_state, o)

        # — 选股（全指标）
        with gr.Tab("🎯 选股"):
            gr.Markdown("### 条件（基于自选股池）")
            
            with gr.Row():
                ma_cb = gr.Checkbox(label="MA5>MA20", info="短期趋势")
                ema_cb = gr.Checkbox(label="EMA12>EMA26", info="指数平滑趋势")
                rsi_cb = gr.Checkbox(label="RSI过滤", info="相对强弱")
                macd_cb = gr.Checkbox(label="MACD过滤", info="动量指标")
            
            with gr.Row():
                ma_th = gr.Slider(minimum=0.98, maximum=1.02, value=1.0, step=0.01, label="MA阈值")
                ema_th = gr.Slider(minimum=0.98, maximum=1.02, value=1.0, step=0.01, label="EMA阈值")
                rsi_low = gr.Number(label="RSI≥", value=30)
                rsi_high = gr.Number(label="RSI≤", value=70)
            
            with gr.Row():
                macd_cond = gr.Radio(["positive","above_signal"], value="positive", label="MACD条件")
                bb_cb = gr.Checkbox(label="跌破布林下轨", info="价格支撑")
                bb_w = gr.Slider(minimum=0.95, maximum=1.05, value=1.0, step=0.01, label="布林带宽系数")
                kdj_cb = gr.Checkbox(label="KDJ超卖", info="随机指标")
            
            with gr.Row():
                kdj_th = gr.Number(label="J值≤", value=20)
                obv_cb = gr.Checkbox(label="OBV条件", info="能量潮")
                obv_cond = gr.Radio(["rising","falling"], value="rising", label="OBV方向")
                cci_cb = gr.Checkbox(label="CCI过滤", info="商品通道")
            
            with gr.Row():
                cci_low = gr.Number(label="CCI≥", value=-100)
                cci_high = gr.Number(label="CCI≤", value=100)
                atr_cb = gr.Checkbox(label="ATR过滤", info="波动率")
                vr_cb = gr.Checkbox(label="VR过滤", info="成交量变异")
            
            with gr.Row():
                atr_th = gr.Number(label="ATR≥", value=1.0)
                vr_low = gr.Number(label="VR≥", value=40)
                vr_high = gr.Number(label="VR≤", value=150)
                psy_cb = gr.Checkbox(label="PSY过滤", info="心理线")
            
            with gr.Row():
                psy_low = gr.Number(label="PSY≥", value=25)
                psy_high = gr.Number(label="PSY≤", value=75)
            
            bb = gr.Button("🚀 筛选",variant="primary")
            out = gr.Markdown()
            dl = gr.File(label="📥 下载CSV", visible=True)
            
            bb.click(lambda a,b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q,r,s,t,u,v,w,x,y,z,sid: 
                     strategy(a,b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q,r,s,t,u,v,w,x,y,z,sid),
                     [ma_cb, ema_cb, rsi_cb, macd_cb, bb_cb, kdj_cb, obv_cb, cci_cb, atr_cb, vr_cb, psy_cb,
                      ma_th, ema_th, rsi_low, rsi_high, macd_cond, bb_w, kdj_th, obv_cond, cci_low, cci_high,
                      atr_th, vr_low, vr_high, psy_low, psy_high, session_state],
                     [out, dl])

        # — 自选股
        with gr.Tab("📋 自选"):
            disp = gr.Textbox(label="列表", value=",".join(load_stocks()), lines=3)
            with gr.Row():
                ain=gr.Textbox(label="添加"); ab=gr.Button("加")
            with gr.Row():
                rin=gr.Textbox(label="移除"); rb=gr.Button("删")
            sm=gr.Textbox(label="状态")
            ab.click(lambda a,b: add_stock(a,b), [ain,disp], [disp,sm])
            rb.click(lambda a,b: rm_stock(a,b), [rin,disp], [disp,sm])

        # — AI 对话（流式 / 工具步骤 / 附件 / 内嵌图，ADR-013/016）
        with gr.Tab("💬 AI对话"):
            agent_tab = build_agent_chat_tab(
                context_provider=lambda question: _chat_page_context(
                    question, portfolio_in.value
                ),
                # 生产入口必须传审计库，否则 run/工具步骤不落 agent_runs/agent_steps。
                db_path=AGENT_DB_PATH,
                # 每个页面的 BYOK 凭证按 session_state 绑定，响应回调据此切换 ambient 凭据。
                credential_state=session_state,
            )
            _SETTINGS["model_status"] = agent_tab["model_status"]

        # — 设置（BYOK）：凭证只进本会话，界面只显示掩码
        with gr.Tab("⚙ 设置"):
            gr.Markdown(
                "### 我的 API 凭证（BYOK）\n"
                "填自己的 Tushare / DeepSeek key，只保存在**当前会话**的服务器内存里；"
                "页面与日志只显示末四位，留空表示「不修改」。"
            )
            settings_md = gr.Markdown(_settings_markdown(""))
            _SETTINGS["settings_md"] = settings_md
            with gr.Row():
                ts_token_in = gr.Textbox(
                    label="Tushare Token", type="password",
                    placeholder="粘贴新的 token（留空＝不修改）",
                )
                ts_url_in = gr.Textbox(
                    label="Tushare API 地址", placeholder="留空＝默认 https://api.tushare.pro",
                )
            with gr.Row():
                ds_key_in = gr.Textbox(
                    label="DeepSeek API Key", type="password",
                    placeholder="粘贴新的 key（留空＝不修改）",
                )
                ds_base_in = gr.Textbox(
                    label="DeepSeek Base URL", placeholder="留空＝默认 https://api.deepseek.com",
                )
            with gr.Row():
                save_btn = gr.Button("保存到本会话", variant="primary", elem_id="ad-save-credentials")
                ts_test_btn = gr.Button("测试 Tushare 连接", elem_id="ad-test-tushare")
                ds_test_btn = gr.Button("测试 DeepSeek 连接", elem_id="ad-test-deepseek")
                clear_btn = gr.Button("清除本会话凭证", elem_id="ad-clear-credentials")
            test_out = gr.Markdown()
            _SETTINGS["save_event"] = save_btn.click(
                _save_session_credentials,
                [session_state, ts_token_in, ts_url_in, ds_key_in, ds_base_in],
                [settings_md, session_state, ts_token_in, ds_key_in],
            )
            ts_test_btn.click(_test_tushare, [session_state, ts_token_in, ts_url_in], test_out)
            ds_test_btn.click(_test_deepseek, [session_state, ds_key_in, ds_base_in], test_out)
            _SETTINGS["clear_event"] = clear_btn.click(
                _clear_session_credentials, session_state, settings_md
            )

    with gr.Tabs():
        # — 多周期（新）
        build_multiperiod_tab()
        # — 每日推荐（新）
        recommend_banner = build_recommend_tab()
        # — 推荐跟踪（新）
        build_track_tab()
        # — 参数优化（新）
        build_optimize_tab()
        # — 多因子 IC（新）
        build_factor_tab()
        # — 策略实验室（新）
        build_strategy_lab_tab()
    with gr.Tabs():
        # — 回测（新）
        build_backtest_tab()

    return recommend_banner


def _data_as_of_label() -> str:
    """Context Bar 的「数据时点」：优先显示缓存内最新交易日；无交易日再退回写入时间。"""
    from pathlib import Path

    from astock.config import CACHE_DIR

    daily = Path(CACHE_DIR) / "daily"
    files = list(daily.glob("*.parquet")) if daily.exists() else []
    if not files:
        return "—（无本地缓存）"
    newest = max(files, key=lambda path: path.stat().st_mtime)
    try:
        frame = pd.read_parquet(newest, columns=["trade_date"])
        latest = pd.to_datetime(frame["trade_date"]).max()
    except (KeyError, ValueError, OSError):
        latest = None
    if latest is not None and not pd.isna(latest):
        return f"{latest.strftime('%Y-%m-%d')} · 本地缓存（交易日）"
    stamp = datetime.datetime.fromtimestamp(newest.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    return f"{stamp} · 本地缓存写入"


def _prefill_command_object(query):
    """命令面板「对象」命令的轻量预填：只写单股代码框，不等取数/LLM。

    预填与体检拆成两个 submit 监听：LLM 慢或失败时，用户也能立刻在代码框看到
    命中的对象（评审 iss-mxf558u7）。
    """
    shell = _SHELL.get("shell")
    if shell is None or not _RESEARCH_SINGLE:
        return gr.update()
    target = resolve_object_target(query, shell.catalog)
    return gr.update(value=target) if target else gr.update()


def _open_command_object(query, theme="light", session_id=""):
    """对象命中时触发体检结果（md/plot/pattern）；代码框由预填监听负责。

    ``theme`` 由命令面板 submit 绑定 ``_RESEARCH_SINGLE["theme_probe"]``，
    保证 Dark 壳层下跳转对象生成的 K 线也走 Dark token（评审 iss-mxgbdz92）。
    """
    shell = _SHELL.get("shell")
    if shell is None or not _RESEARCH_SINGLE:
        return [gr.update()] * 3
    target = resolve_object_target(query, shell.catalog)
    if not target:
        return [gr.update()] * 3
    md, plot, pattern = single(target, "basic", theme, session_id)
    return [md, plot, pattern]


def _refresh_context_bar():
    """每次页面加载刷新视图时点与数据时点，避免常驻进程显示启动时刻。"""
    shell = _SHELL.get("shell")
    if shell is None:
        return gr.update()
    state = replace(
        shell.base_state,
        data_as_of=_data_as_of_label(),
        view_time=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    )
    return render_context_bar_html(state)


def _advisor_workspace_markdown(session_id: str = "") -> dict[str, str]:
    """把 Today / Portfolio 的真实计算结果渲染进 Shell 工作区（ADR-019）。

    数据只来自 Tushare；没有配置账本时不展示任何示例数字，而是给出可执行的
    接入说明，避免把虚构持仓当成用户资产。设置 ``ASTOCK_ADVISOR_DEMO=1``
    时显式进入演示模式，用 ``demo_advisor_context()`` 的虚构家族数据。
    """

    with astock_config.use_session(session_id or None):
        return _advisor_workspace_markdown_impl()


def _advisor_workspace_markdown_impl() -> dict[str, str]:
    if os.getenv("ASTOCK_ADVISOR_DEMO", "").strip() == "1":
        context = demo_advisor_context()
        today = build_today(context)
        portfolio = build_portfolio_review(context, allow_demo=True)
        notice = "> **演示模式**：以下为示例家族虚构资产，不是真实账户，也不能作为投资建议。\n\n"
        return {
            "today": notice + today.to_markdown(),
            "portfolio": notice + portfolio.to_markdown(),
        }

    book_path = os.getenv("ASTOCK_ADVISOR_BOOK", "").strip()
    ips_path = os.getenv("ASTOCK_ADVISOR_IPS", "").strip()
    policy_path = os.getenv("ASTOCK_ADVISOR_POLICY", "").strip()
    missing = [
        name
        for name, value in (
            ("ASTOCK_ADVISOR_BOOK", book_path),
            ("ASTOCK_ADVISOR_IPS", ips_path),
            ("ASTOCK_ADVISOR_POLICY", policy_path),
        )
        if not value
    ]
    if missing:
        return _advisor_setup_markdown(
            "尚未配置资产账本，因此不展示净资产/目标/风险数字。"
            f"缺少环境变量：{', '.join(missing)}。"
        )
    try:
        book = SecuritiesBook.load_json(book_path)
        ips = IpsBook.load_json(ips_path)
        policy = AllocationPolicy.load_json(policy_path)
        context, market = _build_advisor_context_from_tushare(book, ips, policy)
        today = build_today(context)
        portfolio = build_portfolio_review(context, market)
    except Exception as exc:  # noqa: BLE001 - 页面降级必须给出可读原因
        return _advisor_setup_markdown(
            f"驾驶舱取数失败：{type(exc).__name__}: {exc}。未展示任何替代数字。"
        )
    preface = ""
    if market.notes:
        preface = "> **数据降级**：" + "；".join(market.notes) + "。以下数字仅覆盖可用持仓。\n\n"
    return {
        "today": preface + today.to_markdown(),
        "portfolio": preface + portfolio.to_markdown(),
    }


def _advisor_setup_markdown(reason: str) -> dict[str, str]:
    body = (
        "## 接入资产账本\n\n"
        f"> {reason}\n\n"
        "驾驶舱只使用 Tushare 行情与本地账本，不用示例数据冒充真实持仓。\n\n"
        "启动前设置：\n\n"
        "- `ASTOCK_ADVISOR_BOOK`：`SecuritiesBook` JSON（账户/持仓/目标）；\n"
        "- `ASTOCK_ADVISOR_IPS`：`IpsBook` JSON；\n"
        "- `ASTOCK_ADVISOR_POLICY`：`AllocationPolicy` JSON。\n\n"
        "配置后重启应用，Today 与 Portfolio 会自动渲染净资产、目标完成度、风险 X 光、"
        "压力测试与再平衡清单；每个数字都带 `data_as_of` 与来源，并可下钻到证据索引。"
    )
    return {"today": body, "portfolio": body}


def _refresh_workspace_markdown(session_id: str = ""):
    """页面加载/保存/清除 BYOK 后，按当前会话凭证重算 Today/Portfolio。"""

    shell = _SHELL.get("shell")
    components = getattr(shell, "workspace_markdown", None) or {}
    markdown = _advisor_workspace_markdown(session_id or "")
    return [gr.update(value=markdown.get(key, "")) for key in components]


def _refresh_settings_markdown(session_id: str = "") -> str:
    return _settings_markdown((session_id or "").strip())


def _refresh_model_banner(session_id: str = "") -> str:
    return model_status_banner((session_id or "").strip() or None)


def _drop_holdings(book: SecuritiesBook, code: str) -> None:
    """从账本副本移除某只证券的全部持仓（保留账户/现金），用于逐项降级。"""

    for key in [key for key in book.holdings if key[1] == code]:
        book.holdings.pop(key, None)


def _build_advisor_context_from_tushare(
    book: SecuritiesBook,
    ips: IpsBook,
    policy: AllocationPolicy,
):
    """从本地账本 + Tushare 日线构建 AdvisorContext 与 Portfolio 行情。

    只按实际持仓取数；单只缺行情/非本位币时跳过该持仓并记录警告，
    不让一只代码拖垮整页（评审 iss-mxg9qvz9 / iss-mxg8nlj）。
    """

    as_of = datetime.date.today()
    start = (as_of - datetime.timedelta(days=420)).isoformat()
    quotes: dict[str, Quote] = {}
    prices: dict[str, PriceSeries] = {}
    notes: list[str] = []
    filtered = copy.deepcopy(book)
    held_codes = sorted({holding.ts_code for holding in book.holdings.values() if holding.quantity > 0})
    for code in held_codes:
        instrument = book.instruments.get(code)
        if instrument is None:
            notes.append(f"{code} 缺少证券档案，未计入")
            _drop_holdings(filtered, code)
            continue
        if instrument.currency != book.base_currency:
            notes.append(f"{code} 币种 {instrument.currency} 缺少汇率，未计入")
            _drop_holdings(filtered, code)
            continue
        frame = _load_daily(code, start=start, end=as_of.isoformat(), adj="qfq")
        if frame is None or frame.empty:
            notes.append(f"{code} 没有 Tushare 行情，未计入")
            _drop_holdings(filtered, code)
            continue
        dates = pd.to_datetime(frame["trade_date"]).dt.date
        last_date = dates.iloc[-1]
        last_close = float(frame.iloc[-1]["close"])
        quotes[code] = Quote(code, last_close, last_date, "tushare", instrument.currency)
        prices[code] = PriceSeries(code, frame[["trade_date", "close"]], source="tushare", as_of=last_date)

    for key, balance in list(book.cash_balances.items()):
        if balance.currency != book.base_currency:
            notes.append(f"现金 {balance.account_id}/{balance.currency} 缺少汇率，未计入")
            filtered.cash_balances.pop(key, None)

    if not quotes:
        notes.append("没有可用持仓行情，仅展示现金与账本数据")
    snapshot_as_of = max((quote.as_of for quote in quotes.values()), default=as_of)
    snapshot = MarketSnapshot(snapshot_as_of, quotes, {}, "tushare")

    benchmark = None
    try:
        bench_frame = _load_daily("000300.SH", start=start, end=as_of.isoformat(), adj="qfq")
        if bench_frame is not None and not bench_frame.empty:
            bench_as_of = pd.to_datetime(bench_frame["trade_date"]).dt.date.iloc[-1]
            benchmark = PriceSeries(
                "000300.SH",
                bench_frame[["trade_date", "close"]],
                source="tushare",
                as_of=bench_as_of,
            )
    except Exception:  # noqa: BLE001 - 缺基准时风险指标降级为不可用
        benchmark = None

    market = MarketData(
        as_of=snapshot_as_of,
        source="tushare",
        prices=prices,
        benchmark=benchmark,
        profiles={},
        notes=tuple(notes),
    )
    context = build_advisor_context(filtered, snapshot, ips, policy)
    return context, market


with gr.Blocks(title="AStockAgent 私人证券研究台") as app:
    shell = build_advisor_shell(
        research_builder=build_research_tabs,
        objects=[(code, "") for code in load_stocks()],
        data_as_of=_data_as_of_label(),
        view_time=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        workspace_markdown=_advisor_workspace_markdown(),
    )
    _SHELL["shell"] = shell
    # 页面加载/刷新时重新聚合横幅（构建期只算一次，16:40 调度结果进不来）
    bind_banner_refresh(app, shell.research_banner)
    # 命令面板对象跳转：轻量预填代码框 + 独立体检，避免 LLM 拖慢「跳转」
    if _RESEARCH_SINGLE:
        shell.command_box.submit(
            _prefill_command_object,
            shell.command_box,
            _RESEARCH_SINGLE["code"],
        )
        command_inputs = [shell.command_box, _RESEARCH_SINGLE["theme_probe"]]
        if _SETTINGS.get("session") is not None:
            command_inputs.append(_SETTINGS["session"])
        shell.command_box.submit(
            _open_command_object,
            command_inputs,
            [_RESEARCH_SINGLE[key] for key in ("md", "plot", "pattern")],
        )
    # Context Bar 的时点随页面加载刷新
    app.load(_refresh_context_bar, None, shell.context_html)
    workspace_outputs = list((getattr(shell, "workspace_markdown", None) or {}).values())
    session_state = _SETTINGS.get("session")
    if session_state is not None:
        # 页面加载/刷新时发一个会话 id：BYOK 凭证只按它登记（A 的 key 不会给 B 用），
        # 再按这个新 id 重算 Today/Portfolio、设置页与 AI 模型横幅。
        load_event = app.load(_issue_session_id, None, session_state)
        if workspace_outputs:
            load_event = load_event.then(
                _refresh_workspace_markdown, session_state, workspace_outputs
            )
        if _SETTINGS.get("settings_md") is not None:
            load_event = load_event.then(
                _refresh_settings_markdown,
                session_state,
                _SETTINGS["settings_md"],
            )
        if _SETTINGS.get("model_status") is not None:
            load_event = load_event.then(
                _refresh_model_banner, session_state, _SETTINGS["model_status"]
            )
        # 保存/清除 BYOK 后同样刷新根输出与 AI 横幅（不要等整页刷新）。
        for event_key in ("save_event", "clear_event"):
            event = _SETTINGS.get(event_key)
            if event is None:
                continue
            if workspace_outputs:
                event.then(_refresh_workspace_markdown, session_state, workspace_outputs)
            if _SETTINGS.get("settings_md") is not None:
                event.then(
                    _refresh_settings_markdown,
                    session_state,
                    _SETTINGS["settings_md"],
                )
            if _SETTINGS.get("model_status") is not None:
                event.then(
                    _refresh_model_banner, session_state, _SETTINGS["model_status"]
                )

# 研究台的多周期/推荐跟踪/回测都是长任务；默认并发为 1 时一个任务会把整页
# 按钮挂成 pending，用户连续点几个页签就像“死了”。这里给队列足够并发，
# 让导航/短任务不被长任务堵死。
app.queue(default_concurrency_limit=8, max_size=64)

# ====== 12. 启动 ======
def _console(message: str) -> None:
    """控制台输出：Windows 的 GBK 终端编码不了 emoji，降级成纯 ASCII 而不是崩掉启动。"""
    try:
        print(message)
    except UnicodeEncodeError:
        print(message.encode("ascii", "ignore").decode("ascii"))


if __name__ == "__main__":
    # 收盘后自动跑每日推荐（默认 16:00，交易日；ASTOCK_AUTO_RECOMMEND=0 可关闭）
    start_recommend_scheduler()

    host = os.getenv("ASTOCK_HOST", "0.0.0.0").strip() or "0.0.0.0"

    # 单用户密码门（ADR-0021 / astock.access）：有钥匙才允许对外监听，没有注册入口。
    # 首次启动完全没配密码时，astock.deploy 生成一把强密码写入持久数据目录，只打印一次。
    try:
        bootstrap = astock_deploy.ensure_access_password()
        # 必须显式覆盖：.env.example 默认带空的 ASTOCK_ACCESS_PASSWORD=，
        # setdefault 不会替换空串，导致 AccessGate.from_env 又失败（评审 iss-mxwwmnm0）。
        if bootstrap.password:
            os.environ["ASTOCK_ACCESS_PASSWORD"] = bootstrap.password
        gate = AccessGate.from_env()
        gate_on = gate.ensure_startable()
    except (AccessConfigError, OSError) as exc:
        _console(f"❌ 访问门启动失败：{exc}")
        raise SystemExit(2) from exc
    if bootstrap.generated:
        _console("🔑 首次启动已生成访问密码（只显示这一次，请立刻抄进密码管理器）：")
        _console(f"    用户名 {gate.settings.username}   密码 {bootstrap.password}")
        if bootstrap.location:
            _console(f"    已保存到持久数据文件：{bootstrap.location}")
    elif bootstrap.source == "bootstrap-file":
        _console(f"🔑 已从持久数据文件恢复访问密码：{bootstrap.location}")
    elif gate_on:
        _console(
            f"🔒 已启用密码门：用户 {gate.settings.username}（无公开注册；"
            f"连续失败 {gate.settings.max_failures} 次锁定 {gate.settings.lockout_seconds} 秒）"
        )
    else:
        _console("⚠️  未启用密码门（ASTOCK_ACCESS_ALLOW_INSECURE=1）：不要把端口暴露到公网")

    try:
        port = astock_deploy.pick_port(host, int(os.getenv("ASTOCK_PORT", "7861")))
    except (RuntimeError, ValueError) as exc:
        _console(f"❌ {exc}")
        raise SystemExit(2) from exc

    url = f"http://{host}:{port}/"
    try:
        astock_deploy.write_status(
            None,
            {
                "host": host,
                "port": port,
                "pid": os.getpid(),
                "url": url,
                "gate": "password" if gate_on else "insecure",
                "state": "starting",
            },
        )
    except OSError as exc:  # 状态文件写不了不该阻止启动，健康检查会报这一点
        _console(f"⚠️  无法写运行状态文件：{exc}")
    _console(f"✅ 启动中：{url}")

    app.launch(
        server_name=host,
        server_port=port,
        share=False,
        # 每次登录走 access middleware 解析出的真实来源（Caddy 反代取可信 XFF），
        # 限速按来源隔离，不会一个来源的失败把 owner 锁死（评审 iss-mxwwmykw）。
        auth=gate.authenticate_request if gate_on else None,
        app_kwargs=access_app_kwargs(),
        theme=advisor_theme(),
        css=advisor_css(),
        head=advisor_js(),
        allowed_paths=agent_export_allowed_paths(),
    )
