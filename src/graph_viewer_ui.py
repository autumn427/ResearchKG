from __future__ import annotations


GRAPH_VIEWER_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <link rel="icon" href="data:,">
  <title>ResearchKG 图谱结构查看器</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #07111f;
      --panel: rgba(12, 25, 43, .92);
      --panel-2: rgba(17, 34, 56, .78);
      --line: rgba(148, 163, 184, .18);
      --text: #e7eef8;
      --muted: #91a2ba;
      --accent: #58d7c4;
      --accent-2: #74a7ff;
      --danger: #fb7185;
      --shadow: 0 18px 60px rgba(0, 0, 0, .28);
    }
    * { box-sizing: border-box; }
    html, body { width: 100%; height: 100%; margin: 0; overflow: hidden; }
    body {
      font-family: Inter, "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
      color: var(--text);
      background:
        radial-gradient(circle at 18% 8%, rgba(48, 116, 177, .18), transparent 31%),
        radial-gradient(circle at 86% 86%, rgba(25, 151, 139, .14), transparent 34%),
        var(--bg);
    }
    button, input, select { font: inherit; }
    button { color: inherit; }
    .app {
      display: grid;
      grid-template: 72px minmax(0, 1fr) / 300px minmax(420px, 1fr) 340px;
      width: 100%; height: 100%;
    }
    header {
      grid-column: 1 / -1;
      display: grid;
      grid-template-columns: 280px minmax(280px, 720px) 1fr;
      align-items: center;
      gap: 18px;
      padding: 0 20px;
      border-bottom: 1px solid var(--line);
      background: rgba(5, 14, 26, .86);
      backdrop-filter: blur(18px);
      z-index: 5;
    }
    .brand { display: flex; align-items: center; gap: 12px; min-width: 0; }
    .brand-mark {
      width: 38px; height: 38px; border-radius: 12px;
      display: grid; place-items: center;
      color: #06101d; font-weight: 900; letter-spacing: -.06em;
      background: linear-gradient(145deg, #8df4dc, #5da9ff);
      box-shadow: 0 0 34px rgba(88, 215, 196, .2);
    }
    .brand-title { font-size: 15px; font-weight: 760; letter-spacing: .01em; }
    .brand-sub { margin-top: 3px; color: var(--muted); font-size: 11px; }
    .search-bar {
      display: grid;
      grid-template-columns: 132px minmax(100px, 1fr) auto;
      gap: 8px;
      padding: 6px;
      border: 1px solid var(--line);
      border-radius: 14px;
      background: rgba(15, 30, 49, .86);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, .03);
    }
    input, select {
      border: 0; outline: 0; color: var(--text);
      background: transparent;
    }
    select {
      padding: 0 10px; border-right: 1px solid var(--line);
      color: #b9c8da;
    }
    option { color: #0f172a; background: #fff; }
    input { min-width: 0; padding: 0 8px; }
    input::placeholder { color: #657892; }
    .primary, .soft, .icon-btn {
      border: 1px solid transparent;
      cursor: pointer;
      transition: transform .16s ease, background .16s ease, border-color .16s ease;
    }
    .primary:hover, .soft:hover, .icon-btn:hover { transform: translateY(-1px); }
    .primary {
      padding: 9px 17px; border-radius: 10px;
      color: #06111d; font-weight: 760;
      background: linear-gradient(135deg, #79ead3, #74a7ff);
    }
    .soft {
      padding: 8px 11px; border-color: var(--line); border-radius: 10px;
      color: #cbd7e7; background: rgba(255, 255, 255, .035);
    }
    .soft:disabled { opacity: .42; cursor: not-allowed; transform: none; }
    .header-actions { display: flex; justify-content: flex-end; align-items: center; gap: 9px; }
    .connection {
      display: flex; align-items: center; gap: 7px;
      color: var(--muted); font-size: 12px; white-space: nowrap;
    }
    .dot { width: 7px; height: 7px; border-radius: 50%; background: #fbbf24; }
    .dot.ok { background: #5ee6b9; box-shadow: 0 0 14px rgba(94, 230, 185, .5); }
    aside {
      min-height: 0; overflow: auto; scrollbar-width: thin;
      background: var(--panel);
    }
    .left { border-right: 1px solid var(--line); }
    .right { border-left: 1px solid var(--line); }
    .section { padding: 18px; border-bottom: 1px solid var(--line); }
    .section-title {
      display: flex; align-items: center; justify-content: space-between;
      margin-bottom: 12px; color: #c8d5e6;
      font-size: 12px; font-weight: 750; letter-spacing: .08em; text-transform: uppercase;
    }
    .summary-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .metric {
      padding: 12px; border: 1px solid var(--line); border-radius: 12px;
      background: linear-gradient(145deg, rgba(255,255,255,.045), rgba(255,255,255,.012));
    }
    .metric strong { display: block; font-size: 20px; letter-spacing: -.03em; }
    .metric span { display: block; margin-top: 3px; color: var(--muted); font-size: 11px; }
    .pipeline-card {
      margin-top: 10px; padding: 11px 12px; border: 1px solid rgba(121,234,211,.2);
      border-radius: 12px; background: rgba(121,234,211,.035);
    }
    .pipeline-head { display: flex; justify-content: space-between; gap: 8px; font-size: 11px; color: #c8d5e6; }
    .pipeline-head span:last-child { color: #79ead3; }
    .pipeline-track { height: 5px; margin: 8px 0; overflow: hidden; border-radius: 999px; background: rgba(255,255,255,.08); }
    .pipeline-fill { height: 100%; width: 0; border-radius: inherit; background: linear-gradient(90deg, #79ead3, #74a7ff); transition: width .35s ease; }
    .pipeline-detail { color: var(--muted); font-size: 10px; line-height: 1.65; white-space: pre-line; }
    .result-list, .related-list, .claim-list, .claim-relation-list, .trace-list { display: grid; gap: 7px; }
    .empty-list { color: var(--muted); font-size: 12px; line-height: 1.7; }
    .result {
      width: 100%; padding: 10px 11px; text-align: left;
      border: 1px solid transparent; border-radius: 11px;
      background: rgba(255,255,255,.025); cursor: pointer;
    }
    .result:hover { border-color: rgba(116, 167, 255, .34); background: rgba(116,167,255,.07); }
    .result-label {
      overflow: hidden; color: #e8eff9; font-size: 13px; line-height: 1.45;
      display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
    }
    .result-meta {
      display: flex; justify-content: space-between; gap: 8px;
      margin-top: 7px; color: var(--muted); font-size: 10px;
    }
    .trace-form { display: grid; gap: 8px; }
    .trace-form > input {
      height: 38px; padding: 0 10px; border: 1px solid var(--line); border-radius: 10px;
      background: rgba(255,255,255,.025);
    }
    .trace-controls { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 8px; }
    .trace-controls select {
      height: 36px; padding: 0 9px; border: 1px solid var(--line); border-radius: 10px;
      background: rgba(255,255,255,.025);
    }
    .trace-boundaries {
      padding: 8px 9px; border: 1px solid var(--line); border-radius: 10px;
      background: rgba(255,255,255,.018);
    }
    .trace-boundaries summary { color: #8fa3bc; font-size: 10px; cursor: pointer; }
    .trace-boundary-grid {
      display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 9px;
    }
    .trace-boundary-grid label { display: grid; gap: 4px; color: #71859f; font-size: 9px; }
    .trace-boundary-grid input, .trace-boundary-grid select {
      width: 100%; height: 32px; padding: 0 8px; border: 1px solid var(--line);
      border-radius: 8px; color: #cbd7e7; background: rgba(255,255,255,.025);
    }
    .lineage-controls { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .lineage-controls select {
      height: 36px; padding: 0 9px; border: 1px solid var(--line); border-radius: 10px;
      background: rgba(255,255,255,.025);
    }
    .lineage-controls button { grid-column: 1 / -1; }
    .trace-summary { margin: 10px 0 8px; color: #7f93ad; font-size: 10px; line-height: 1.55; }
    .trace-card {
      width: 100%; padding: 10px; text-align: left; border: 1px solid var(--line); border-radius: 11px;
      color: inherit; background: rgba(255,255,255,.025); cursor: pointer;
    }
    .trace-card:hover { border-color: rgba(88,215,196,.34); background: rgba(88,215,196,.06); }
    .trace-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .trace-year { color: #79ead3; font: 750 10px/1 ui-monospace, monospace; }
    .trace-score { color: #7890ad; font: 700 9px/1 ui-monospace, monospace; }
    .trace-title { margin-top: 7px; color: #e2ebf7; font-size: 11px; line-height: 1.45; }
    .trace-claim { margin-top: 6px; color: #8295ad; font-size: 9px; line-height: 1.5; }
    .trace-citation {
      margin-top: 7px; padding: 6px 7px; border-radius: 7px;
      color: #9ff2df; background: rgba(88,215,196,.09);
      border: 1px solid rgba(88,215,196,.2); font-size: 9px; line-height: 1.5;
    }
    .qa-form { display: grid; gap: 8px; }
    .qa-form textarea {
      width: 100%; min-height: 74px; resize: vertical; padding: 10px;
      border: 1px solid var(--line); border-radius: 10px; outline: 0;
      color: var(--text); background: rgba(255,255,255,.025); font: inherit; line-height: 1.45;
    }
    .qa-actions { display: grid; grid-template-columns: 1fr auto; gap: 8px; align-items: center; }
    .qa-actions label { display: flex; align-items: center; gap: 7px; color: var(--muted); font-size: 11px; }
    .qa-answer { margin-top: 10px; color: #dbe7f5; font-size: 12px; line-height: 1.7; white-space: pre-wrap; }
    .qa-boundary { margin-top: 8px; color: #7f93ad; font-size: 10px; line-height: 1.55; }
    .qa-evidence { display: grid; gap: 7px; margin-top: 10px; }
    .qa-node-groups { display: grid; gap: 8px; margin-top: 10px; }
    .qa-node-group {
      padding: 8px 9px; border: 1px solid var(--line); border-radius: 10px;
      background: rgba(255,255,255,.018);
    }
    .qa-node-group summary { color: #8fa3bc; font-size: 10px; cursor: pointer; }
    .qa-node-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
    .qa-node-chip {
      max-width: 100%; padding: 5px 7px; border: 1px solid var(--line); border-radius: 8px;
      color: #cbd7e7; background: rgba(255,255,255,.025); cursor: pointer;
      font-size: 10px; line-height: 1.35; text-align: left;
    }
    .qa-card {
      width: 100%; padding: 10px; text-align: left; border: 1px solid var(--line); border-radius: 10px;
      color: inherit; background: rgba(255,255,255,.025); cursor: pointer;
    }
    .qa-card:hover { border-color: rgba(116,167,255,.34); background: rgba(116,167,255,.07); }
    .qa-card-title { color: #e2ebf7; font-size: 12px; line-height: 1.45; }
    .qa-card-meta { margin-top: 5px; color: #7f93ad; font-size: 10px; line-height: 1.5; }
    .legend { display: grid; gap: 8px; }
    .legend-row, .filter-row {
      display: flex; align-items: center; justify-content: space-between;
      gap: 9px; color: #b8c6d8; font-size: 11px;
    }
    .legend-name { display: flex; align-items: center; gap: 8px; }
    .swatch { width: 9px; height: 9px; border-radius: 50%; box-shadow: 0 0 10px currentColor; }
    .filter-list { display: grid; gap: 9px; }
    .filter-row label { display: flex; align-items: center; gap: 8px; min-width: 0; cursor: pointer; }
    .filter-row input { accent-color: var(--accent); }
    .filter-count { color: #667994; }
    main { position: relative; min-width: 0; min-height: 0; overflow: hidden; }
    canvas {
      display: block; width: 100%; height: 100%;
      cursor: grab; touch-action: none;
    }
    canvas.dragging { cursor: grabbing; }
    .canvas-top {
      position: absolute; top: 14px; left: 14px; right: 14px;
      display: flex; align-items: center; justify-content: space-between;
      pointer-events: none;
    }
    .mode-chip, .graph-counter {
      padding: 7px 10px; border: 1px solid var(--line); border-radius: 999px;
      color: #b9c9db; font-size: 11px;
      background: rgba(7,17,31,.72); backdrop-filter: blur(10px);
    }
    .canvas-controls {
      position: absolute; right: 14px; bottom: 14px;
      display: grid; grid-template-columns: repeat(3, 38px); gap: 7px;
    }
    .icon-btn {
      width: 38px; height: 38px; border-color: var(--line); border-radius: 11px;
      background: rgba(9, 22, 38, .88); color: #c8d4e5; font-weight: 750;
      box-shadow: var(--shadow);
    }
    .hint {
      position: absolute; left: 50%; bottom: 16px; transform: translateX(-50%);
      color: #6f829b; font-size: 10px; pointer-events: none;
    }
    .node-title { font-size: 18px; font-weight: 770; line-height: 1.45; letter-spacing: -.02em; }
    .type-badge {
      display: inline-flex; align-items: center; margin-bottom: 9px;
      padding: 4px 8px; border-radius: 999px; font-size: 10px; font-weight: 750;
      border: 1px solid rgba(255,255,255,.1); background: rgba(255,255,255,.04);
    }
    .node-id {
      margin-top: 10px; padding: 9px; border: 1px solid var(--line); border-radius: 9px;
      color: #7f91aa; background: rgba(0,0,0,.12); font: 10px/1.5 ui-monospace, monospace;
      word-break: break-all;
    }
    .detail-actions { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 13px; }
    .detail-actions button:disabled { opacity: .42; cursor: wait; }
    .detail-block { margin-top: 17px; }
    .detail-label { margin-bottom: 8px; color: #778ba5; font-size: 10px; letter-spacing: .08em; text-transform: uppercase; }
    .detail-text { color: #b7c6d8; font-size: 12px; line-height: 1.7; white-space: pre-wrap; }
    .relation-bars { display: grid; gap: 8px; }
    .relation-row { display: grid; grid-template-columns: minmax(0,1fr) auto; gap: 8px; font-size: 11px; }
    .relation-row span:first-child { overflow: hidden; text-overflow: ellipsis; color: #afbdd0; }
    .relation-row span:last-child { color: #7690ae; }
    .claim-note {
      margin-bottom: 9px; padding: 9px 10px; border: 1px solid rgba(244,189,104,.22); border-radius: 10px;
      color: #aabbd0; background: rgba(244,189,104,.055); font-size: 10px; line-height: 1.55;
    }
    .quality-card, .claim-card {
      padding: 10px; border: 1px solid var(--line); border-radius: 10px;
      background: rgba(255,255,255,.025);
    }
    .quality-head, .claim-head, .claim-relation-head {
      display: flex; align-items: flex-start; justify-content: space-between; gap: 8px;
      color: #dbe6f4; font-size: 11px; font-weight: 700;
    }
    .quality-score { color: #f4bd68; font: 750 14px/1 ui-monospace, monospace; }
    .claim-text { margin-top: 6px; color: #bdcadb; font-size: 11px; line-height: 1.58; }
    .claim-meta { margin-top: 6px; color: #6f829b; font-size: 9px; line-height: 1.5; }
    .claim-relation-card {
      width: 100%; padding: 10px; text-align: left; border: 1px solid var(--line); border-radius: 11px;
      color: inherit; background: rgba(255,255,255,.025); cursor: pointer;
    }
    .claim-relation-card:hover { background: rgba(255,255,255,.055); }
    .claim-relation-card.positive { border-color: rgba(94,230,185,.28); }
    .claim-relation-card.negative { border-color: rgba(255,118,118,.34); }
    .claim-relation-title { color: #e6edf7; font-size: 11px; line-height: 1.45; }
    .signed-score { flex: 0 0 auto; font: 800 13px/1 ui-monospace, monospace; }
    .signed-score.positive { color: #5ee6b9; }
    .signed-score.negative { color: #ff7676; }
    .signed-score.neutral { color: #8ea1b9; }
    .signed-track { position: relative; height: 5px; margin: 9px 0 7px; border-radius: 99px; background: #16263a; overflow: hidden; }
    .signed-track::after { content: ''; position: absolute; left: 50%; top: 0; bottom: 0; width: 1px; background: rgba(255,255,255,.28); }
    .signed-fill { position: absolute; top: 0; bottom: 0; border-radius: 99px; }
    .signed-fill.positive { background: #5ee6b9; }
    .signed-fill.negative { background: #ff7676; }
    .evidence-pair { margin-top: 8px; padding-top: 8px; border-top: 1px solid rgba(255,255,255,.07); }
    .evidence-side { margin-top: 4px; color: #91a4bc; font-size: 9px; line-height: 1.5; }
    .evidence-side strong { color: #c4d1e1; font-weight: 700; }
    .citation-list { display: grid; gap: 8px; }
    .citation-card { padding: 9px; border: 1px solid rgba(255,118,118,.2); border-radius: 9px; background: rgba(255,118,118,.045); }
    .citation-title { color: #e4edf8; font-size: 11px; line-height: 1.5; }
    .citation-meta { margin-top: 4px; color: #ff9b9b; font-size: 9px; }
    .citation-quote { margin-top: 7px; color: #9fb0c5; font-size: 9px; line-height: 1.55; white-space: pre-wrap; }
    .loading {
      width: 14px; height: 14px; border: 2px solid rgba(255,255,255,.18);
      border-top-color: var(--accent); border-radius: 50%; animation: spin .8s linear infinite;
    }
    @keyframes spin { to { transform: rotate(360deg); } }
    .toast {
      position: fixed; left: 50%; top: 84px; z-index: 20;
      transform: translate(-50%, -12px); opacity: 0; pointer-events: none;
      max-width: min(520px, 88vw); padding: 10px 14px; border: 1px solid var(--line); border-radius: 11px;
      color: #dce6f4; background: rgba(12,25,43,.96); box-shadow: var(--shadow);
      font-size: 12px; transition: opacity .2s, transform .2s;
    }
    .toast.show { opacity: 1; transform: translate(-50%, 0); }
    @media (max-width: 1100px) {
      .app { grid-template-columns: 250px minmax(380px, 1fr) 300px; }
      header { grid-template-columns: 220px 1fr auto; }
      .brand-sub { display: none; }
    }
    @media (max-width: 820px) {
      .app { grid-template: 118px minmax(0,1fr) / 1fr; }
      header { grid-template: 48px 52px / 1fr auto; gap: 7px; padding: 8px 12px; }
      .search-bar { grid-column: 1 / -1; }
      .connection { display: none; }
      aside { display: none; }
      main { grid-row: 2; }
      .hint { display: none; }
    }
  </style>
</head>
<body>
  <div class="app">
    <header>
      <div class="brand">
        <div class="brand-mark">KG</div>
        <div>
          <div class="brand-title">ResearchKG 结构查看器</div>
          <div class="brand-sub">只读浏览 · 证据关系 · 本地安全访问</div>
        </div>
      </div>
      <form class="search-bar" id="searchForm">
        <select id="typeSelect" aria-label="节点类型"><option value="">全部类型</option></select>
        <input id="searchInput" autocomplete="off" placeholder="搜索论文、作者、机构或节点 ID">
        <button class="primary" type="submit">搜索</button>
      </form>
      <div class="header-actions">
        <button class="soft" id="semanticSearchButton" disabled>语义检索</button>
        <button class="soft" id="neo4jSearchButton" disabled>Neo4j 查询</button>
        <button class="soft" id="overviewButton">结构总览</button>
        <div class="connection"><span class="dot" id="healthDot"></span><span id="healthText">连接中</span></div>
      </div>
    </header>

    <aside class="left">
      <section class="section">
        <div class="section-title"><span>数据概况</span><span id="readonlyLabel">只读</span></div>
        <div class="summary-grid">
          <div class="metric"><strong id="nodeMetric">—</strong><span>节点</span></div>
          <div class="metric"><strong id="edgeMetric">—</strong><span>关系</span></div>
          <div class="metric"><strong id="paperMetric">—</strong><span>论文</span></div>
          <div class="metric"><strong id="typeMetric">—</strong><span>节点类型</span></div>
        </div>
        <div class="pipeline-card" id="pipelineCard">
          <div class="pipeline-head"><span>引用网络流水线</span><span id="pipelineStage">读取中</span></div>
          <div class="pipeline-track"><div class="pipeline-fill" id="pipelineFill"></div></div>
          <div class="pipeline-detail" id="pipelineDetail">正在读取采集与导入进度…</div>
        </div>
      </section>
      <section class="section">
        <div class="section-title"><span>搜索结果</span><span id="resultCount">0</span></div>
        <div class="result-list" id="searchResults">
          <div class="empty-list">输入名称或节点 ID。也可以在结构总览中点击一种节点类型。</div>
        </div>
      </section>
      <section class="section">
        <div class="section-title"><span>观点溯源 Agent</span><span>1–3 层</span></div>
        <form class="trace-form" id="traceForm">
          <input id="traceInput" autocomplete="off" required placeholder="输入核心观点，如：数字经济">
          <div class="trace-controls">
            <select id="traceDepth" aria-label="游走深度">
              <option value="1">1 层 · 精确</option>
              <option value="2" selected>2 层 · 推荐</option>
              <option value="3">3 层 · 探索</option>
            </select>
            <button class="primary" id="traceSubmit" type="submit">生成脉络</button>
            <button class="soft" id="reviewSubmit" type="button">生成综述</button>
          </div>
          <details class="trace-boundaries">
            <summary>检索边界与上下文预算</summary>
            <div class="trace-boundary-grid">
              <label>每层最大分支
                <select id="traceBranching">
                  <option value="2">2 · 严格</option>
                  <option value="4" selected>4 · 推荐</option>
                  <option value="6">6 · 扩展</option>
                  <option value="8">8 · 最大</option>
                </select>
              </label>
              <label>最多论文节点
                <input id="traceMaxNodes" type="number" min="2" max="50" step="1" value="25">
              </label>
              <label>上下文字符预算
                <select id="traceContextBudget">
                  <option value="8000">8,000 · 演示</option>
                  <option value="16000">16,000 · 精简</option>
                  <option value="24000" selected>24,000 · 推荐</option>
                  <option value="48000">48,000 · 扩展</option>
                </select>
              </label>
              <label>最小路径分数
                <input id="traceMinPathScore" type="number" min="0" max="1" step="0.01" value="0.05">
              </label>
            </div>
          </details>
        </form>
        <div class="trace-summary" id="traceSummary">输入观点后生成可审计的论文时间线。</div>
        <div class="trace-list" id="traceResults"></div>
      </section>
      <section class="section">
        <div class="section-title"><span>引用谱系</span><span>仅已核验 CITES</span></div>
        <div class="lineage-controls">
          <select id="lineageDirection" aria-label="引用谱系方向">
            <option value="ancestors">上溯思想来源</option>
            <option value="descendants">查看下游影响</option>
            <option value="both" selected>双向谱系</option>
          </select>
          <select id="lineageDepth" aria-label="引用谱系深度">
            <option value="1">1 层</option>
            <option value="2" selected>2 层</option>
            <option value="3">3 层</option>
          </select>
          <button class="primary" id="lineageRun" type="button" disabled>查看所选论文谱系</button>
        </div>
        <div class="trace-summary" id="lineageSummary">先在图中选择一篇论文。</div>
        <div class="trace-list" id="lineageResults"></div>
      </section>
      <section class="section">
        <div class="section-title"><span>节点图例</span></div>
        <div class="legend" id="legend"></div>
      </section>
      <section class="section">
        <div class="section-title"><span>关系筛选</span><button class="soft" id="showAllRelations">全选</button></div>
        <div class="filter-list" id="relationFilters"><div class="empty-list">载入图后显示。</div></div>
      </section>
    </aside>

    <main id="viewport">
      <canvas id="graphCanvas" aria-label="交互式知识图谱"></canvas>
      <div class="canvas-top">
        <div class="mode-chip" id="modeChip">结构总览</div>
        <div class="graph-counter" id="graphCounter">0 节点 · 0 关系</div>
      </div>
      <div class="canvas-controls">
        <button class="icon-btn" id="zoomOut" title="缩小">−</button>
        <button class="icon-btn" id="fitButton" title="适应画布">◎</button>
        <button class="icon-btn" id="zoomIn" title="放大">＋</button>
      </div>
      <div class="hint">拖动画布 · 滚轮缩放 · 点击查看详情 · 双击展开一跳关系</div>
    </main>

    <aside class="right">
      <section class="section" id="qaPanel">
        <div class="section-title"><span>问答 Agent</span><span>只读证据</span></div>
        <form class="qa-form" id="qaForm">
          <textarea id="qaInput" required placeholder="询问图谱：这篇论文的观点是什么？有哪些相关论文？引用情况如何？"></textarea>
          <div class="qa-actions">
            <label><input id="qaUseSelected" type="checkbox" checked> 使用所选节点</label>
            <label><input id="qaUseWalk" type="checkbox"> 两层游走</label>
            <button class="primary" id="qaSubmit" type="submit">提问</button>
          </div>
        </form>
        <div class="qa-answer" id="qaAnswer">可直接问统计、节点说明、引用、相关论文和论点问题。</div>
        <div class="qa-boundary" id="qaBoundary"></div>
        <div class="qa-node-groups" id="qaNodeGroups"></div>
        <div class="qa-evidence" id="qaEvidence"></div>
      </section>
      <section class="section" id="detailPanel">
        <div class="section-title"><span>节点详情</span><span id="detailState">未选择</span></div>
        <div class="empty-list" id="detailEmpty">点击图中的节点查看属性和关系。结构总览中的类型节点可点击搜索实例。</div>
        <div id="detailContent" hidden>
          <div class="type-badge" id="detailType"></div>
          <div class="node-title" id="detailTitle"></div>
          <div class="node-id" id="detailId"></div>
          <div class="detail-actions">
            <button class="soft" id="expandButton">展开关系</button>
            <button class="soft" id="replaceButton">以此为中心</button>
            <button class="soft" id="relatedButton">相关论文</button>
            <button class="soft" id="claimButton">论点图谱</button>
            <button class="soft" id="tracePaperButton">从此溯源</button>
            <button class="soft" id="reviewPaperButton">从此生成综述</button>
            <button class="soft" id="copyButton">复制 ID</button>
          </div>
          <div class="detail-block" id="resolutionBlock" hidden>
            <div class="detail-label">实体消歧</div>
            <div class="detail-text" id="resolutionSummary"></div>
            <div class="relation-bars" id="resolutionMembers"></div>
          </div>
          <div class="detail-block">
            <div class="detail-label">关系统计</div>
            <div class="relation-bars" id="detailRelations"></div>
          </div>
          <div class="detail-block" id="abstractBlock" hidden>
            <div class="detail-label">摘要</div>
            <div class="detail-text" id="detailAbstract"></div>
          </div>
          <div class="detail-block" id="citationBlock" hidden>
            <div class="detail-label">引用证据（参考文献原文）</div>
            <div class="citation-list" id="citationEvidence"></div>
          </div>
          <div class="detail-block" id="claimBlock" hidden>
            <div class="detail-label">论点、证据质量与有符号关系</div>
            <div id="claimAssessment"></div>
          </div>
          <div class="detail-block" id="relatedBlock" hidden>
            <div class="detail-label">可解释相关论文</div>
            <div class="related-list" id="relatedResults"></div>
          </div>
        </div>
      </section>
    </aside>
  </div>
  <div class="toast" id="toast"></div>

  <script>
    'use strict';
    const TYPE_META = {
      paper: {name: '论文', color: '#66d9c3'},
      claim: {name: '论点', color: '#f2dd72'},
      author: {name: '作者', color: '#77a8ff'},
      institution: {name: '机构', color: '#f4bd68'},
      venue: {name: '期刊', color: '#c38cff'},
      topic: {name: '主题', color: '#ff7f9e'},
      referenced_work: {name: '参考文献', color: '#8e9db1'},
      research_field: {name: '研究领域', color: '#5be58d'},
      method: {name: '研究方法', color: '#46c9f2'},
      research_school: {name: '研究流派', color: '#ff9671'},
      industry: {name: '行业', color: '#e6dd70'},
      academic_lineage: {name: '学术传承', color: '#ff6b6b'},
      innovation_type: {name: '创新类型', color: '#b8e36d'}
    };
    const RELATION_COLORS = {
      AUTHORED_BY: '#78aaff', AFFILIATED_WITH: '#e8b966', PUBLISHED_IN: '#bd86f5',
      HAS_TOPIC: '#fa7898', CITES: '#ff7676', REFERENCES_WORK: '#8e9db1', IN_FIELD: '#58dd8d',
      USES_METHOD: '#45c9ef', APPLIES_TO_INDUSTRY: '#ded66d',
      TRACE_RELATED: '#74a7ff', GRAPH_RETRIEVAL: '#74a7ff', ASSERTS: '#f2dd72',
      CLAIM_AGREES_WITH: '#5ee6b9', CLAIM_CONTRADICTS_WITH: '#ff7676',
      CLAIM_NEUTRAL_TO: '#8e9db1', CLAIM_SUPPORT: '#5ee6b9', CLAIM_CONTRADICTION: '#ff7676'
    };
    const state = {
      nodes: new Map(), edges: new Map(), hiddenRelations: new Set(),
      selected: null, hovered: null, schemaMode: true, lineageMode: false, walkMode: false,
      panX: 0, panY: 0, zoom: 1, dragging: null, panning: false,
      pointerStart: null, lastPointer: null, width: 0, height: 0, dpr: 1
    };
    const canvas = document.getElementById('graphCanvas');
    const ctx = canvas.getContext('2d');
    const viewport = document.getElementById('viewport');
    const formatter = new Intl.NumberFormat('zh-CN');
    const el = function(id) { return document.getElementById(id); };

    async function api(path) {
      const response = await fetch(path, {headers: {'Accept': 'application/json'}});
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || '请求失败');
      return data;
    }
    function toast(message) {
      const node = el('toast');
      node.textContent = message;
      node.classList.add('show');
      clearTimeout(toast.timer);
      toast.timer = setTimeout(function() { node.classList.remove('show'); }, 2400);
    }
    function short(value, limit) {
      value = String(value || '');
      return value.length > limit ? value.slice(0, limit - 1) + '…' : value;
    }
    function typeName(type) { return (TYPE_META[type] || {name: type}).name; }
    function typeColor(type) { return (TYPE_META[type] || {color: '#8da0b8'}).color; }
    function relationColor(relation) { return RELATION_COLORS[relation] || '#61748e'; }

    async function loadStats() {
      try {
        const stats = await api('/api/stats');
        el('nodeMetric').textContent = formatter.format(stats.nodes);
        el('edgeMetric').textContent = formatter.format(stats.edges);
        el('paperMetric').textContent = formatter.format(stats.node_counts.paper || 0);
        el('typeMetric').textContent = Object.keys(stats.node_counts).length;
        const resolutionCounts = stats.entity_resolution && stats.entity_resolution.candidate_counts || {};
        const pendingResolution = Number(resolutionCounts.pending || 0);
        el('readonlyLabel').textContent = pendingResolution ?
          '只读 · ' + formatter.format(pendingResolution) + ' 对待自动消歧' : '只读';
        el('readonlyLabel').title = pendingResolution ?
          '中等证据由双轮 AI 自动判定；不一致或低置信度时保持分离。' :
          '实体候选已完成自动消歧。';
        el('healthDot').classList.add('ok');
        el('healthText').textContent = 'SQLite 只读连接正常';
        const semanticReady = !!(stats.semantic_index && stats.semantic_index.available &&
          stats.semantic_index.indexed_papers === stats.semantic_index.papers);
        el('semanticSearchButton').disabled = !semanticReady;
        el('semanticSearchButton').title = semanticReady ?
          '已索引 ' + formatter.format(stats.semantic_index.indexed_papers) + ' 篇论文' :
          '语义索引尚未完成';
        renderTypeControls(stats.node_counts);
        await loadCitationPipelineStatus();
        await loadNeo4jStatus();
      } catch (error) {
        el('healthText').textContent = '连接失败';
        toast(error.message);
      }
    }
    async function loadCitationPipelineStatus() {
      try {
        const results = await Promise.all([
          api('/api/citation-pipeline/status'),
          api('/api/citation-pagerank/status')
        ]);
        const status = results[0];
        const pagerank = results[1];
        const forecast = status.coverage_forecast || {};
        const labels = {
          collecting: '采集中', pending_import: '待导入',
          ready_for_collection: '等待采集', complete: '已完成',
          not_configured: '未配置'
        };
        const total = Number(status.total_papers || 0);
        const collected = Number(status.collected_source_records || 0);
        const imported = Number(status.imported_source_records || 0);
        const pending = Number(status.pending_import_records || 0);
        const failed = Number(status.failed_source_papers || 0);
        const network = Number(status.papers_in_verified_citation_network || 0);
        const networkRemaining = Number(status.verified_citation_network_papers_remaining || 0);
        const collectionPercent = total ? Math.min(100, collected * 100 / total) : 0;
        const networkPercent = Number(status.verified_citation_network_coverage || 0) * 100;
        const networkTargetPercent = Number(status.verified_citation_network_target || 0.30) * 100;
        const networkTargetText = networkRemaining > 0 ?
          ' · 距离 ' + networkTargetPercent.toFixed(0) + '% 目标还差 ' +
            formatter.format(networkRemaining) + ' 篇' :
          ' · 已达到 ' + networkTargetPercent.toFixed(0) + '% 目标';
        let forecastText = '';
        if (forecast.available && networkRemaining > 0) {
          const marginalGain = Number(forecast.marginal_network_papers_per_source || 0) * 100;
          if (forecast.target_reachable_with_current_corpus) {
            forecastText = '\n近期每100篇约新增 ' + marginalGain.toFixed(1) +
              ' 篇入网 · 预计还需导入约 ' +
              formatter.format(forecast.estimated_additional_source_records || 0) + ' 篇';
          } else {
            forecastText = '\n近期每100篇约新增 ' + marginalGain.toFixed(1) +
              ' 篇入网 · 按当前趋势需同时提升解析率';
          }
        }
        el('pipelineStage').textContent = labels[status.stage] || status.stage || '未知';
        el('pipelineFill').style.width = collectionPercent.toFixed(2) + '%';
        el('pipelineDetail').textContent =
          '已抓取 ' + formatter.format(collected) + ' / ' + formatter.format(total) +
          '（' + collectionPercent.toFixed(1) + '%）· 已导入 ' + formatter.format(imported) +
          ' · 待导入 ' + formatter.format(pending) +
          (failed ? ' · 异常冷却 ' + formatter.format(failed) : '') + '\n' +
          '可信引用网络 ' + formatter.format(network) + ' 篇（' + networkPercent.toFixed(1) + '%）' +
          networkTargetText + forecastText + '\n' +
          (pagerank.available ?
            'PageRank ' + (pagerank.fresh ? '已评分 ' : '待刷新 ') + formatter.format(pagerank.scored_papers || 0) +
            ' 篇（' + (Number(pagerank.coverage_ratio || 0) * 100).toFixed(1) + '%）' :
            'PageRank 尚未计算');
      } catch (error) {
        el('pipelineStage').textContent = '不可用';
        el('pipelineDetail').textContent = error.message;
      }
    }
    async function loadNeo4jStatus() {
      try {
        const status = await api('/api/neo4j/status');
        if (!status.available) {
          el('neo4jSearchButton').disabled = true;
          return;
        }
        el('neo4jSearchButton').disabled = status.status !== 'ok';
        if (status.status === 'ok') {
          el('healthText').textContent = 'SQLite + Neo4j 已同步';
          el('healthText').title = 'Neo4j ' + status.version + ' · ' +
            formatter.format(status.nodes) + ' 节点 · ' +
            formatter.format(status.relationships) + ' 关系';
        } else {
          el('healthText').textContent = 'Neo4j 数据不一致';
          el('healthDot').classList.remove('ok');
        }
      } catch (error) {
        el('neo4jSearchButton').disabled = true;
        el('healthText').textContent = 'SQLite 正常 · Neo4j 不可用';
      }
    }
    function renderTypeControls(counts) {
      const select = el('typeSelect');
      const legend = el('legend');
      Object.entries(counts).sort(function(a, b) { return b[1] - a[1]; }).forEach(function(entry) {
        const type = entry[0], count = entry[1];
        const option = document.createElement('option');
        option.value = type;
        option.textContent = typeName(type) + ' · ' + formatter.format(count);
        select.appendChild(option);
        const row = document.createElement('div');
        row.className = 'legend-row';
        const name = document.createElement('div');
        name.className = 'legend-name';
        const swatch = document.createElement('span');
        swatch.className = 'swatch';
        swatch.style.color = typeColor(type);
        swatch.style.background = typeColor(type);
        const text = document.createElement('span');
        text.textContent = typeName(type);
        name.append(swatch, text);
        const number = document.createElement('span');
        number.textContent = formatter.format(count);
        row.append(name, number);
        legend.appendChild(row);
      });
    }

    function resetGraph() {
      state.nodes.clear(); state.edges.clear(); state.hiddenRelations.clear();
      state.selected = null; state.hovered = null;
      state.lineageMode = false; state.walkMode = false;
      renderDetails(null); updateGraphMeta(); renderRelationFilters();
    }
    function addNode(raw, x, y) {
      if (state.nodes.has(raw.node_id)) {
        Object.assign(state.nodes.get(raw.node_id), raw);
        return state.nodes.get(raw.node_id);
      }
      const node = Object.assign({}, raw, {
        x: Number.isFinite(x) ? x : (Math.random() - .5) * 200,
        y: Number.isFinite(y) ? y : (Math.random() - .5) * 160,
        vx: 0, vy: 0, pinned: false
      });
      state.nodes.set(node.node_id, node);
      return node;
    }
    function addEdge(raw) {
      const key = raw.edge_id || [raw.source_id, raw.relation_type, raw.target_id].join('|');
      state.edges.set(key, Object.assign({}, raw, {edge_id: key}));
    }
    function schemaPosition(type, index) {
      const positions = {
        paper: [-210, 0], author: [-30, -90], institution: [200, -90],
        venue: [-10, 120], topic: [-185, 155], research_field: [-220, -150],
        industry: [195, 145], method: [20, -180], research_school: [145, -185],
        academic_lineage: [245, 25], innovation_type: [120, 205], referenced_work: [280, 205]
      };
      return positions[type] || [Math.cos(index) * 220, Math.sin(index) * 180];
    }
    async function showSchema() {
      try {
        el('modeChip').textContent = '结构总览';
        const data = await api('/api/schema');
        resetGraph();
        state.schemaMode = true;
        data.nodes.forEach(function(node, index) {
          const position = schemaPosition(node.node_type, index);
          const item = addNode(node, position[0], position[1]);
          item.pinned = true;
        });
        data.edges.forEach(addEdge);
        fitGraph();
        renderRelationFilters();
        updateGraphMeta();
      } catch (error) { toast(error.message); }
    }

    async function searchNodes(query, type, source) {
      el('searchResults').innerHTML = '<div class="empty-list">正在搜索…</div>';
      try {
        if (source === 'semantic' && !(query || '').trim()) {
          throw new Error('语义检索需要输入论文题目或核心观点。');
        }
        const endpoint = source === 'neo4j' ? '/api/neo4j/search' :
          (source === 'semantic' ? '/api/semantic-search' : '/api/search');
        const path = endpoint + '?q=' + encodeURIComponent(query || '') +
          '&type=' + encodeURIComponent(type || '') + '&limit=30';
        const data = await api(path);
        renderSearchResults(data.results);
        if (source === 'neo4j') toast('已通过 Neo4j 查询 ' + data.results.length + ' 个节点');
        if (source === 'semantic') toast('已通过标题与摘要向量召回 ' + data.results.length + ' 篇论文');
      } catch (error) {
        el('searchResults').innerHTML = '';
        toast(error.message);
      }
    }
    function renderSearchResults(rows) {
      const container = el('searchResults');
      container.innerHTML = '';
      el('resultCount').textContent = rows.length;
      if (!rows.length) {
        container.innerHTML = '<div class="empty-list">没有找到匹配节点。</div>';
        return;
      }
      rows.forEach(function(row) {
        const button = document.createElement('button');
        button.className = 'result';
        const label = document.createElement('div');
        label.className = 'result-label';
        label.textContent = row.label;
        const meta = document.createElement('div');
        meta.className = 'result-meta';
        const left = document.createElement('span');
        left.textContent = typeName(row.node_type || 'paper');
        const right = document.createElement('span');
        right.textContent = row.query_score === undefined ?
          formatter.format(row.degree || 0) + ' 条关系' :
          '混合 ' + Number(row.query_score).toFixed(3) +
          (row.semantic_score === undefined ? ' · 关键词命中' :
            ' · 向量 ' + Number(row.semantic_score).toFixed(3));
        if (Number(row.cluster_size || 1) > 1) {
          right.textContent += ' · ' + formatter.format(row.cluster_size) + ' 条来源记录已消歧';
        }
        meta.append(left, right);
        button.append(label, meta);
        button.addEventListener('click', function() { loadNeighborhood(row.node_id, false); });
        container.appendChild(button);
      });
    }

    async function loadNeighborhood(nodeId, append) {
      try {
        el('modeChip').textContent = append ? '扩展关系' : '节点邻域';
        const data = await api('/api/neighborhood?id=' + encodeURIComponent(nodeId) + '&limit=100');
        if (!append || state.schemaMode) resetGraph();
        state.schemaMode = false;
        const centerExisting = state.nodes.get(nodeId);
        const centerX = centerExisting ? centerExisting.x : 0;
        const centerY = centerExisting ? centerExisting.y : 0;
        const incoming = data.nodes.filter(function(node) { return !state.nodes.has(node.node_id); });
        if (state.nodes.size + incoming.length > 300) {
          toast('画布最多保留 300 个节点，请先以目标节点为中心重新查看。');
          if (append) return;
        }
        data.nodes.forEach(function(node, index) {
          const angle = index * Math.PI * 2 / Math.max(1, data.nodes.length - 1);
          const radius = node.node_id === nodeId ? 0 : 145 + (index % 4) * 22;
          addNode(node, centerX + Math.cos(angle) * radius, centerY + Math.sin(angle) * radius);
        });
        data.edges.forEach(addEdge);
        const center = state.nodes.get(nodeId);
        if (center) { center.central = true; center.degree = data.total_degree; }
        renderRelationFilters();
        updateGraphMeta();
        await selectNode(center);
        if (!append) fitGraph();
        if (data.truncated) toast('该节点关系较多，当前均衡展示前 ' + data.returned_edges + ' 条。');
      } catch (error) { toast(error.message); }
    }

    function renderRelationFilters() {
      const container = el('relationFilters');
      const counts = new Map();
      state.edges.forEach(function(edge) {
        counts.set(edge.relation_type, (counts.get(edge.relation_type) || 0) + Number(edge.count || 1));
      });
      container.innerHTML = '';
      if (!counts.size) {
        container.innerHTML = '<div class="empty-list">载入图后显示。</div>';
        return;
      }
      Array.from(counts.entries()).sort(function(a, b) { return b[1] - a[1]; }).forEach(function(entry) {
        const relation = entry[0], count = entry[1];
        const row = document.createElement('div');
        row.className = 'filter-row';
        const label = document.createElement('label');
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = !state.hiddenRelations.has(relation);
        checkbox.addEventListener('change', function() {
          if (checkbox.checked) state.hiddenRelations.delete(relation);
          else state.hiddenRelations.add(relation);
        });
        const text = document.createElement('span');
        text.textContent = relation;
        label.append(checkbox, text);
        const number = document.createElement('span');
        number.className = 'filter-count';
        number.textContent = formatter.format(count);
        row.append(label, number);
        container.appendChild(row);
      });
    }
    function updateGraphMeta() {
      el('graphCounter').textContent = state.nodes.size + ' 节点 · ' + state.edges.size + ' 关系';
    }

    async function selectNode(node) {
      state.selected = node || null;
      if (!node) { renderDetails(null); return; }
      if (node.aggregate) {
        renderDetails({center: node, total_degree: null, relation_summary: []});
        return;
      }
      if (node.virtual && node.node_type === 'claim') {
        const counts = new Map();
        state.edges.forEach(function(edge) {
          if (edge.source_id !== node.node_id && edge.target_id !== node.node_id) return;
          const direction = edge.source_id === node.node_id ? 'out' : 'in';
          const key = edge.relation_type + '|' + direction;
          counts.set(key, (counts.get(key) || 0) + 1);
        });
        const relationSummary = Array.from(counts.entries()).map(function(entry) {
          const parts = entry[0].split('|');
          return {relation_type: parts[0], direction: parts[1], total: entry[1]};
        });
        renderDetails({
          center: node,
          total_degree: relationSummary.reduce(function(total, item) { return total + item.total; }, 0),
          relation_summary: relationSummary,
          citation_evidence: []
        });
        return;
      }
      renderDetails({center: node, loading: true, relation_summary: []});
      const selectedId = node.node_id;
      try {
        const data = await api('/api/neighborhood?id=' + encodeURIComponent(selectedId) + '&limit=1');
        if (!state.selected || state.selected.node_id !== selectedId) return;
        Object.assign(node, data.center, {degree: data.total_degree});
        renderDetails(data);
      } catch (error) { toast(error.message); }
    }
    function renderDetails(data) {
      const empty = el('detailEmpty'), content = el('detailContent');
      if (!data || !data.center) {
        empty.hidden = false; content.hidden = true; el('detailState').textContent = '未选择';
        if (!state.lineageMode) {
          el('lineageSummary').textContent = '先在图中选择一篇论文。';
          el('lineageResults').innerHTML = '';
        }
        return;
      }
      const node = data.center;
      empty.hidden = true; content.hidden = false;
      el('detailState').textContent = node.aggregate ? '类型节点' : '已选择';
      el('detailType').textContent = typeName(node.node_type);
      el('detailType').style.color = typeColor(node.node_type);
      el('detailTitle').textContent = node.label;
      el('detailId').textContent = node.node_id;
      const resolutionBlock = el('resolutionBlock');
      const resolution = data.resolution || null;
      const supportsResolution = node.node_type === 'author' || node.node_type === 'institution';
      resolutionBlock.hidden = !supportsResolution || !!node.aggregate || !resolution;
      el('resolutionMembers').innerHTML = '';
      if (!resolutionBlock.hidden) {
        const resolved = Number(resolution.cluster_size || 1) > 1;
        const resolutionLink = (resolution.resolution_links || [])[0] || null;
        const modeNames = {
          rule_strong_identifier: '强标识规则',
          rule_strong_author_context: '作者多维强证据规则',
          rule_strong_institution_context: '机构多维强证据规则',
          ai_same: '双轮 AI 一致判定',
          legacy_confirmed_v2: '历史确认记录迁移'
        };
        const method = resolutionLink ?
          (modeNames[resolutionLink.resolution_mode] || resolutionLink.resolution_mode) : '';
        const confidence = resolutionLink && resolutionLink.confidence !== null ?
          ('，置信度 ' + Number(resolutionLink.confidence).toFixed(2)) : '';
        el('resolutionSummary').textContent = resolved ?
          ('已将 ' + resolution.cluster_size + ' 条来源记录归入同一规范实体；当前按“' +
            resolution.canonical_label + '”统一查询。判定方式：' + (method || '自动消歧') +
            confidence + '。原始节点和关系仍保留。') :
          '当前自动证据不足以合并，仍按独立实体展示；AI 不确定时默认保持分离。';
        (resolution.members || []).slice(0, 8).forEach(function(member) {
          const row = document.createElement('div');
          row.className = 'relation-row';
          const label = document.createElement('span');
          label.textContent = member.label + (member.is_canonical ? '（规范记录）' : '（来源记录）');
          const source = document.createElement('span');
          source.textContent = member.source_code || member.source || '无来源编号';
          row.append(label, source);
          el('resolutionMembers').appendChild(row);
        });
      }
      el('expandButton').textContent = node.aggregate ? '查看此类节点' : '展开关系';
      el('expandButton').hidden = !!(node.virtual && node.node_type === 'claim');
      el('replaceButton').hidden = !!node.aggregate || !!(node.virtual && node.node_type === 'claim');
      el('relatedButton').hidden = node.node_type !== 'paper' || !!node.aggregate;
      el('claimButton').hidden = node.node_type !== 'paper' || !!node.aggregate;
      el('tracePaperButton').hidden = node.node_type !== 'paper' || !!node.aggregate;
      el('reviewPaperButton').hidden = node.node_type !== 'paper' || !!node.aggregate;
      el('relatedButton').disabled = !!data.loading;
      el('claimButton').disabled = !!data.loading;
      el('tracePaperButton').disabled = !!data.loading;
      el('reviewPaperButton').disabled = !!data.loading;
      el('lineageRun').disabled = node.node_type !== 'paper' || !!node.aggregate || !!data.loading;
      if (!state.lineageMode) {
        el('lineageResults').innerHTML = '';
        el('lineageSummary').textContent =
          node.node_type === 'paper' && !node.aggregate ?
            (data.loading ? '正在载入论文引用信息…' :
              '已选择《' + short(node.label, 34) + '》，可查看 1–3 层引用谱系。') :
            '当前节点不是论文，请先选择一篇论文。';
      }
      const relations = el('detailRelations');
      relations.innerHTML = '';
      if (node.aggregate) {
        const row = document.createElement('div');
        row.className = 'relation-row';
        row.innerHTML = '<span>节点总数</span><span>' + formatter.format(node.count || 0) + '</span>';
        relations.appendChild(row);
      } else if (data.loading) {
        relations.innerHTML = '<div class="loading"></div>';
      } else if (!data.relation_summary.length) {
        relations.innerHTML = '<div class="empty-list">暂无关系。</div>';
      } else {
        data.relation_summary.forEach(function(item) {
          const row = document.createElement('div');
          row.className = 'relation-row';
          const label = document.createElement('span');
          label.textContent = item.relation_type + (item.direction === 'in' ? ' ←' : ' →');
          const count = document.createElement('span');
          count.textContent = formatter.format(item.total);
          row.append(label, count);
          relations.appendChild(row);
        });
      }
      const abstractText = node.properties && node.properties.abstract ? node.properties.abstract : '';
      el('abstractBlock').hidden = !abstractText;
      el('detailAbstract').textContent = abstractText ? short(abstractText, 900) : '';
      const citationRows = data.citation_evidence || [];
      const citationBlock = el('citationBlock');
      const citationContainer = el('citationEvidence');
      citationContainer.innerHTML = '';
      citationBlock.hidden = citationRows.length === 0;
      citationRows.forEach(function(item) {
        const card = document.createElement('div');
        card.className = 'citation-card';
        const title = document.createElement('div');
        title.className = 'citation-title';
        const other = item.direction === 'out' ? item.target : item.source;
        const provisional = item.relation_type === 'REFERENCES_WORK';
        title.textContent = (provisional ?
          (item.direction === 'out' ? '参考文献 → ' : '文献来源 ← ') :
          (item.direction === 'out' ? '引用 → ' : '被引用 ← ')) +
          other.label + (other.year ? '（' + other.year + '）' : '');
        const meta = document.createElement('div');
        meta.className = 'citation-meta';
        meta.textContent = provisional ?
          '待解析文献 · ' + (item.properties.reference_type || '未知类型') :
          (item.properties.resolution_method || '精确解析') +
            ' · 置信度 ' + Number(item.confidence).toFixed(2);
        const quote = document.createElement('div');
        quote.className = 'citation-quote';
        const matches = item.evidence && item.evidence.matches ? item.evidence.matches : [];
        quote.textContent = matches.length ? short(matches[0].raw_reference, 420) : '原文证据未载入';
        card.append(title, meta, quote);
        citationContainer.appendChild(card);
      });
      el('relatedBlock').hidden = true;
      el('claimBlock').hidden = true;
    }

    function signedClass(score) {
      if (score === null || score === undefined || Math.abs(score) < .0005) return 'neutral';
      return score > 0 ? 'positive' : 'negative';
    }
    function signedText(score) {
      if (score === null || score === undefined) return '不可比较';
      return (score >= 0 ? '+' : '') + Number(score).toFixed(3);
    }
    function addText(parent, className, value) {
      const node = document.createElement('div');
      node.className = className;
      node.textContent = value;
      parent.appendChild(node);
      return node;
    }
    async function loadClaimRelations() {
      const node = state.selected;
      if (!node || node.node_type !== 'paper') return;
      el('claimBlock').hidden = false;
      el('claimAssessment').innerHTML = '<div class="loading"></div>';
      try {
        const responses = await Promise.all([
          api('/api/claim-relations?paper_id=' + encodeURIComponent(node.node_id) + '&limit=12'),
          api('/api/argument-graph?paper_id=' + encodeURIComponent(node.node_id) + '&limit=12')
        ]);
        const data = responses[0], graph = responses[1];
        if (!state.selected || state.selected.node_id !== node.node_id) return;
        renderArgumentGraph(graph, node.node_id);
        el('claimBlock').hidden = false;
        renderClaimAssessment(data);
      } catch (error) {
        el('claimAssessment').innerHTML = '<div class="empty-list">加载失败。</div>';
        toast(error.message);
      }
    }
    function renderClaimAssessment(data) {
      const root = el('claimAssessment');
      root.innerHTML = '';
      const note = addText(
        root,
        'claim-note',
        '实验性、未校准：正分表示一致/支持倾向，负分表示矛盾/反驳倾向；不可比较不会强行记为 0。'
      );
      note.title = data.formula.expression;
      if (data.status === 'not_initialized' || data.status === 'not_processed') {
        addText(root, 'empty-list', '该论文尚未进行论点提取和关系评分。');
        return;
      }
      if (data.quality) {
        const quality = document.createElement('div');
        quality.className = 'quality-card';
        const head = document.createElement('div');
        head.className = 'quality-head';
        const label = document.createElement('span');
        label.textContent = '证据质量 · ' + data.quality.quality_label;
        const score = document.createElement('span');
        score.className = 'quality-score';
        score.textContent = Number(data.quality.quality_score).toFixed(2);
        head.append(label, score);
        quality.appendChild(head);
        const qualityComponents = data.quality.components || {};
        addText(
          quality,
          'claim-meta',
          qualityComponents.note || '只衡量来源、内容完整性与可审计性，不代表论文结论真实或同行评审等级。'
        );
        (qualityComponents.warnings || []).forEach(function(warning) {
          addText(quality, 'claim-meta', '⚠ ' + warning);
        });
        root.appendChild(quality);
      }
      const claimTitle = document.createElement('div');
      claimTitle.className = 'detail-label';
      claimTitle.style.marginTop = '12px';
      claimTitle.textContent = '抽取论点（' + data.claims.length + '）';
      root.appendChild(claimTitle);
      const claimList = document.createElement('div');
      claimList.className = 'claim-list';
      if (!data.claims.length) {
        addText(claimList, 'empty-list', data.processing && data.processing.message ? data.processing.message : '没有可审计的论点句。');
      }
      data.claims.forEach(function(claim) {
        const card = document.createElement('div');
        card.className = 'claim-card';
        const head = document.createElement('div');
        head.className = 'claim-head';
        const name = document.createElement('span');
        name.textContent = '论点 ' + claim.claim_order;
        const confidence = document.createElement('span');
        confidence.textContent = '提取置信度 ' + Number(claim.extraction_confidence).toFixed(2);
        head.append(name, confidence);
        card.appendChild(head);
        addText(card, 'claim-text', claim.claim_text);
        const time = claim.temporal_text || '未发现论点级明确时间；发表年 ' + (claim.publication_year || '未知');
        addText(card, 'claim-meta', '时间：' + time + ' · 方法：' + claim.extraction_method);
        claimList.appendChild(card);
      });
      root.appendChild(claimList);

      const relationTitle = document.createElement('div');
      relationTitle.className = 'detail-label';
      relationTitle.style.marginTop = '12px';
      relationTitle.textContent = '已评分论文关系（' + data.relations.length + '）';
      root.appendChild(relationTitle);
      const relationList = document.createElement('div');
      relationList.className = 'claim-relation-list';
      if (!data.relations.length) {
        addText(relationList, 'empty-list', '已有论点，但尚未与候选论文完成 NLI 评分。');
      }
      data.relations.forEach(function(relation) {
        const scoreValue = relation.signed_score;
        const kind = signedClass(scoreValue);
        const card = document.createElement('button');
        card.className = 'claim-relation-card ' + kind;
        const head = document.createElement('div');
        head.className = 'claim-relation-head';
        const title = document.createElement('span');
        title.className = 'claim-relation-title';
        title.textContent = relation.other_paper.label;
        const score = document.createElement('span');
        score.className = 'signed-score ' + kind;
        score.textContent = signedText(scoreValue);
        head.append(title, score);
        card.appendChild(head);
        const track = document.createElement('div');
        track.className = 'signed-track';
        if (scoreValue !== null && scoreValue !== undefined) {
          const fill = document.createElement('div');
          fill.className = 'signed-fill ' + kind;
          fill.style.width = (Math.abs(scoreValue) * 50) + '%';
          fill.style.left = scoreValue >= 0 ? '50%' : (50 - Math.abs(scoreValue) * 50) + '%';
          track.appendChild(fill);
        }
        card.appendChild(track);
        addText(
          card,
          'claim-meta',
          relation.relation_label + ' · 可比较 ' + relation.comparable_pairs + '/' + relation.total_claim_pairs +
          (relation.assessment_confidence !== null && relation.assessment_confidence !== undefined ?
            ' · 证据置信度 ' + Number(relation.assessment_confidence).toFixed(2) : '') +
          (relation.mixed_evidence ? ' · 同时存在正反证据' : '')
        );
        if (relation.evidence_pairs.length) {
          const evidence = relation.evidence_pairs[0];
          const pair = document.createElement('div');
          pair.className = 'evidence-pair';
          addText(pair, 'evidence-side', '本论文：' + short(evidence.selected_claim, 150));
          addText(pair, 'evidence-side', '对方：' + short(evidence.other_claim, 150));
          card.appendChild(pair);
        }
        card.title = '模型：' + relation.model_name + ' @ ' + relation.model_revision + '；分数未经人工标注校准';
        card.addEventListener('click', function() { loadNeighborhood(relation.other_paper.node_id, false); });
        relationList.appendChild(card);
      });
      root.appendChild(relationList);
    }

    function renderArgumentGraph(data, paperId) {
      resetGraph();
      state.schemaMode = false;
      el('modeChip').textContent = '论点关系图 · 正负分';
      const claims = data.nodes.filter(function(node) { return node.node_type === 'claim'; });
      const papers = data.nodes.filter(function(node) { return node.node_type === 'paper'; });
      papers.forEach(function(node, index) {
        const selected = node.node_id === paperId;
        const y = selected ? 0 : (index - (papers.length - 1) / 2) * 95;
        const item = addNode(node, selected ? -270 : 270, y);
        if (selected) item.central = true;
      });
      claims.forEach(function(node, index) {
        const angle = index * Math.PI * 2 / Math.max(1, claims.length);
        addNode(node, Math.cos(angle) * 110, Math.sin(angle) * 155);
      });
      data.edges.forEach(addEdge);
      state.selected = state.nodes.get(paperId) || null;
      if (state.selected) {
        renderDetails({center: state.selected, total_degree: 0, relation_summary: [], citation_evidence: []});
      }
      renderRelationFilters();
      updateGraphMeta();
      fitGraph();
      if (!data.summary.comparable_claim_relations) {
        toast('已显示论文与论点；当前没有可比较的正负论点边。');
      }
    }

    async function loadRelated() {
      const node = state.selected;
      if (!node || node.node_type !== 'paper') return;
      el('relatedBlock').hidden = false;
      el('relatedResults').innerHTML = '<div class="loading"></div>';
      try {
        const data = await api('/api/related?paper_id=' + encodeURIComponent(node.node_id) + '&limit=8');
        renderRelated(data.results);
      } catch (error) {
        el('relatedResults').innerHTML = '<div class="empty-list">加载失败。</div>';
        toast(error.message);
      }
    }
    function renderRelated(rows) {
      const container = el('relatedResults');
      container.innerHTML = '';
      if (!rows.length) {
        container.innerHTML = '<div class="empty-list">没有满足条件的相关论文。</div>';
        return;
      }
      rows.forEach(function(row) {
        const button = document.createElement('button');
        button.className = 'result';
        const label = document.createElement('div');
        label.className = 'result-label';
        label.textContent = row.label;
        const meta = document.createElement('div');
        meta.className = 'result-meta';
        const reasons = row.explanations.slice(0, 2).map(function(item) {
          return item.label || item.feature_type;
        }).join(' · ');
        const left = document.createElement('span');
        left.textContent = short(reasons, 24);
        const right = document.createElement('span');
        right.textContent = row.relatedness_score.toFixed(2);
        meta.append(left, right);
        button.append(label, meta);
        button.addEventListener('click', function() { loadNeighborhood(row.node_id, false); });
        container.appendChild(button);
      });
    }

    function renderGraphCitationWalk(data) {
      resetGraph();
      state.schemaMode = false;
      state.walkMode = true;
      const summary = data.summary || {};
      el('modeChip').textContent = 'Two-layer walk · Graph + CITES';
      const rows = data.nodes || [];
      const byLayer = {seed: [], graph_retrieval: [], citation_network: []};
      rows.forEach(function(row) {
        const layer = byLayer[row.walk_layer] ? row.walk_layer : 'graph_retrieval';
        byLayer[layer].push(row);
      });
      const layerX = {seed: -360, graph_retrieval: 0, citation_network: 360};
      Object.keys(byLayer).forEach(function(layer) {
        const group = byLayer[layer];
        group.forEach(function(row, index) {
          const y = (index - (group.length - 1) / 2) * 92;
          const node = addNode({
            node_id: row.node_id,
            node_type: 'paper',
            label: row.title || row.label,
            title: row.title,
            year: row.year,
            source: row.source,
            source_url: row.source_url,
            walk: true,
            walk_layer: row.walk_layer,
            matched_walk_layers: row.matched_walk_layers || [row.walk_layer],
            central: row.walk_layer === 'seed',
            path_score: row.walk_score || row.seed_retrieval_score || 0
          }, layerX[layer], y);
          node.pinned = true;
        });
      });
      (data.paths || []).forEach(function(path, index) {
        if (!state.nodes.has(path.source_id) || !state.nodes.has(path.target_id)) return;
        addEdge({
          edge_id: 'walk:' + index,
          source_id: path.source_id,
          target_id: path.target_id,
          relation_type: path.path_type === 'citation_network' ? 'CITES' : 'GRAPH_RETRIEVAL',
          confidence: path.confidence,
          walk: true,
          path_type: path.path_type,
          traversal: path.traversal,
          score: path.score,
          raw_reference: path.raw_reference,
          assertion_boundary: path.assertion_boundary
        });
      });
      renderRelationFilters();
      updateGraphMeta();
      fitGraph();
    }

    function walkLayerName(layer) {
      if (layer === 'seed') return 'Seed';
      if (layer === 'citation_network') return 'CITES';
      return 'Graph';
    }

    function opinionTraceParameters() {
      const boundedInt = function(id, fallback, minimum, maximum) {
        const value = Number.parseInt(el(id).value, 10);
        return Number.isFinite(value) ? Math.max(minimum, Math.min(maximum, value)) : fallback;
      };
      const pathScore = Number.parseFloat(el('traceMinPathScore').value);
      return {
        depth: boundedInt('traceDepth', 2, 1, 3),
        branching: boundedInt('traceBranching', 4, 1, 8),
        maxNodes: boundedInt('traceMaxNodes', 25, 2, 50),
        maxContextChars: boundedInt('traceContextBudget', 24000, 2000, 100000),
        minPathScore: Number.isFinite(pathScore) ? Math.max(0, Math.min(1, pathScore)) : 0.05
      };
    }
    function opinionTraceQuery(parameters) {
      return '&depth=' + encodeURIComponent(parameters.depth) +
        '&branching=' + encodeURIComponent(parameters.branching) +
        '&max_nodes=' + encodeURIComponent(parameters.maxNodes) +
        '&max_context_chars=' + encodeURIComponent(parameters.maxContextChars) +
        '&min_path_score=' + encodeURIComponent(parameters.minPathScore);
    }
    async function runOpinionTrace(query, paperId) {
      const submit = el('traceSubmit');
      const parameters = opinionTraceParameters();
      el('traceResults').innerHTML = '<div class="loading"></div>';
      el('traceSummary').textContent = '正在执行受限图游走并整理观点证据…';
      submit.disabled = true;
      try {
        const path = '/api/opinion-trace?' +
          (paperId ? 'paper_id=' + encodeURIComponent(paperId) : 'q=' + encodeURIComponent(query)) +
          opinionTraceQuery(parameters);
        const data = await api(path);
        renderOpinionTrace(data);
      } catch (error) {
        el('traceResults').innerHTML = '<div class="empty-list">生成失败。</div>';
        el('traceSummary').textContent = error.message;
        toast(error.message);
      } finally {
        submit.disabled = false;
      }
    }
    function renderOpinionTrace(data) {
      const summary = data.summary;
      const pruning = summary.pruned_by_reason || {};
      const pruningNames = {
        already_selected: '重复节点', context_budget: '超出预算', context_budget_seed: '种子超出预算',
        weak_query_anchor: '查询关联弱', low_path_score: '路径分数低', max_nodes: '节点上限'
      };
      const pruningText = Object.keys(pruning).filter(function(key) { return pruning[key]; }).map(function(key) {
        return (pruningNames[key] || key) + ' ' + pruning[key];
      }).join('，');
      const contextUsed = Number(summary.context_chars_used || 0).toLocaleString('zh-CN');
      const contextLimit = Number(data.parameters.max_context_chars || 0).toLocaleString('zh-CN');
      el('traceSummary').textContent =
        summary.selected_papers + ' 篇论文 · ' + summary.walk_edges + ' 条游走边 · ' +
        (summary.verified_citation_edges || 0) + ' 条已核验引用边 · ' +
        summary.claim_scored_edges + ' 条观点评分边 · 上下文 ' + contextUsed + '/' + contextLimit +
        ' 字符 · 剪枝 ' + (summary.pruned_candidates || 0) + ' 个' +
        (pruningText ? '（' + pruningText + '）' : '');
      const container = el('traceResults');
      container.innerHTML = '';
      resetGraph();
      state.schemaMode = false;
      el('modeChip').textContent = '观点溯源 · ' + data.parameters.depth + ' 层 · 预算 ' + contextLimit;
      const years = data.timeline.map(function(row) { return Number(row.year); }).filter(Number.isFinite);
      const minYear = years.length ? Math.min.apply(null, years) : 0;
      const maxYear = years.length ? Math.max.apply(null, years) : minYear + 1;
      data.timeline.forEach(function(row, index) {
        const yearRatio = Number.isFinite(Number(row.year)) ?
          (Number(row.year) - minYear) / Math.max(1, maxYear - minYear) : .5;
        const node = addNode({
          node_id: row.node_id, node_type: 'paper', label: row.title || row.label,
          title: row.title, year: row.year, source: row.source, source_url: row.source_url,
          trace: true, claims: row.claims, path_score: row.path_score, central: row.seed
        }, -320 + yearRatio * 640, -130 + row.depth * 130 + (index % 3) * 24);
        node.pinned = true;
      });
      const incoming = new Map();
      data.walk_edges.forEach(function(edge, index) {
        if (!state.nodes.has(edge.source_id) || !state.nodes.has(edge.target_id)) return;
        const score = edge.claim_relation && edge.claim_relation.signed_score;
        const relation = edge.verified_citation ? 'CITES' :
          (score === null || score === undefined ? 'TRACE_RELATED' :
          (score >= 0 ? 'CLAIM_SUPPORT' : 'CLAIM_CONTRADICTION'));
        addEdge({
          edge_id: 'trace:' + index, source_id: edge.source_id, target_id: edge.target_id,
          relation_type: relation, trace: true,
          verified_citation: !!edge.verified_citation,
          citation_directions: edge.citation_directions || [],
          selection_evidence: edge.selection_evidence || []
        });
        if (!incoming.has(edge.target_id)) incoming.set(edge.target_id, edge);
      });
      data.timeline.forEach(function(row) {
        const card = document.createElement('button');
        card.className = 'trace-card';
        const head = document.createElement('div');
        head.className = 'trace-head';
        const year = document.createElement('span');
        year.className = 'trace-year';
        year.textContent = row.year || '年份未知';
        const score = document.createElement('span');
        score.className = 'trace-score';
        score.textContent = '第 ' + row.depth + ' 层 · ' + Number(row.path_score).toFixed(3);
        head.append(year, score);
        const title = document.createElement('div');
        title.className = 'trace-title';
        title.textContent = row.title || row.label;
        card.append(head, title);
        if (row.claims && row.claims.length) {
          const claim = document.createElement('div');
          claim.className = 'trace-claim';
          claim.textContent = short(row.claims[0].claim_text, 86);
          card.appendChild(claim);
        }
        const edge = incoming.get(row.node_id);
        if (edge && edge.claim_relation) {
          const relation = document.createElement('div');
          relation.className = 'trace-claim';
          relation.textContent = edge.claim_relation.relation_label + ' · ' + signedText(edge.claim_relation.signed_score) + ' · 未校准';
          card.appendChild(relation);
        }
        if (edge && edge.verified_citation) {
          const citation = document.createElement('div');
          citation.className = 'trace-citation';
          const evidence = (edge.selection_evidence || []).find(function(item) {
            return item.type === 'verified_citation';
          });
          const directions = (edge.citation_directions || []).map(function(direction) {
            return direction === 'out' ? '当前论文引用该文' : '该文引用当前论文';
          }).join(' / ');
          const rawReference = evidence && evidence.evidence && evidence.evidence.raw_reference;
          citation.textContent = '已核验直接引用' + (directions ? ' · ' + directions : '') +
            (rawReference ? ' · 原始参考文献：' + short(rawReference, 100) : '');
          card.appendChild(citation);
        }
        card.addEventListener('click', async function() {
          const node = state.nodes.get(row.node_id);
          if (!node) return;
          await selectNode(node);
          await loadClaimRelations();
        });
        container.appendChild(card);
      });
      renderRelationFilters();
      updateGraphMeta();
      fitGraph();
      toast('观点脉络已生成；点击左侧论文查看原文证据。');
    }

    async function runOpinionReview(query, paperId) {
      const button = el('reviewSubmit');
      const parameters = opinionTraceParameters();
      el('traceResults').innerHTML = '<div class="loading"></div>';
      el('traceSummary').textContent = '正在检索论文、核对引用并组织证据化综述…';
      button.disabled = true;
      try {
        const path = '/api/opinion-review?' +
          (paperId ? 'paper_id=' + encodeURIComponent(paperId) : 'q=' + encodeURIComponent(query)) +
          opinionTraceQuery(parameters);
        renderOpinionReview(await api(path));
      } catch (error) {
        el('traceResults').innerHTML = '<div class="empty-list">综述生成失败。</div>';
        el('traceSummary').textContent = error.message;
        toast(error.message);
      } finally {
        button.disabled = false;
      }
    }
    function renderOpinionReview(data) {
      const sections = data.sections;
      const summary = data.trace_summary;
      el('traceSummary').textContent = sections.title + ' · ' +
        summary.selected_papers + ' 篇证据论文 · ' +
        summary.verified_citation_edges + ' 条已核验引用边';
      const container = el('traceResults');
      container.innerHTML = '';
      const overview = document.createElement('div');
      overview.className = 'trace-card';
      const overviewTitle = document.createElement('div');
      overviewTitle.className = 'trace-title';
      overviewTitle.textContent = '综述摘要';
      const overviewText = document.createElement('div');
      overviewText.className = 'trace-claim';
      overviewText.textContent = sections.overview;
      overview.append(overviewTitle, overviewText);
      container.appendChild(overview);
      (sections.development_stages || []).forEach(function(stage) {
        const card = document.createElement('div');
        card.className = 'trace-card';
        const head = document.createElement('div');
        head.className = 'trace-head';
        const title = document.createElement('span');
        title.className = 'trace-year';
        title.textContent = stage.title;
        const period = document.createElement('span');
        period.className = 'trace-score';
        period.textContent = stage.period;
        head.append(title, period);
        const narrative = document.createElement('div');
        narrative.className = 'trace-claim';
        narrative.textContent = stage.narrative;
        card.append(head, narrative);
        container.appendChild(card);
      });
      const evidenceTitle = document.createElement('div');
      evidenceTitle.className = 'trace-summary';
      evidenceTitle.textContent = '证据目录（点击查看图谱邻域）';
      container.appendChild(evidenceTitle);
      (data.evidence_catalog || []).slice(0, 12).forEach(function(row) {
        const card = document.createElement('button');
        card.className = 'trace-card';
        card.textContent = '[' + row.evidence_id + '] ' + (row.year || '年份未知') + ' · ' + row.title;
        card.addEventListener('click', function() { loadNeighborhood(row.paper_id, false); });
        container.appendChild(card);
      });
      toast('证据化综述已生成；[P编号] 可回查论文节点。');
    }

    async function runQA() {
      const question = el('qaInput').value.trim();
      if (!question) { toast('请输入问题。'); return; }
      const button = el('qaSubmit');
      const selectedId = el('qaUseSelected').checked && state.selected && !state.selected.aggregate ? state.selected.node_id : '';
      const useWalk = el('qaUseWalk').checked ? '1' : '0';
      button.disabled = true;
      el('qaAnswer').textContent = '正在检索图谱证据…';
      el('qaBoundary').textContent = '';
      el('qaNodeGroups').innerHTML = '';
      el('qaEvidence').innerHTML = '<div class="loading"></div>';
      try {
        const data = await api('/api/qa?q=' + encodeURIComponent(question) +
          '&node_id=' + encodeURIComponent(selectedId) + '&limit=6&walk=' + useWalk);
        renderQA(data);
      } catch (error) {
        el('qaAnswer').textContent = error.message;
        el('qaNodeGroups').innerHTML = '';
        el('qaEvidence').innerHTML = '';
        toast(error.message);
      } finally {
        button.disabled = false;
      }
    }
    function renderQA(data) {
      el('qaAnswer').textContent = data.answer || '没有生成答案。';
      el('qaBoundary').textContent = data.boundary || '';
      if (data.walk) {
        renderGraphCitationWalk(data.walk);
      }
      renderQANodeGroups(data);
      const container = el('qaEvidence');
      container.innerHTML = '';
      const evidence = data.evidence || [];
      if (!evidence.length) {
        container.innerHTML = '<div class="empty-list">没有可展示的证据卡。</div>';
        return;
      }
      evidence.forEach(function(item) {
        const card = document.createElement(item.node_id ? 'button' : 'div');
        card.className = 'qa-card';
        const title = document.createElement('div');
        title.className = 'qa-card-title';
        title.textContent = item.title || item.kind || '证据';
        const meta = document.createElement('div');
        meta.className = 'qa-card-meta';
        meta.textContent = (item.kind || '证据') +
          (item.score === undefined || item.score === null ? '' : ' · ' + Number(item.score).toFixed(3)) +
          (item.text ? ' · ' + short(item.text, 160) : '');
        card.append(title, meta);
        if (item.node_id) {
          card.addEventListener('click', function() { loadNeighborhood(item.node_id, false); });
        }
        container.appendChild(card);
      });
    }

    function renderQANodeGroups(data) {
      const container = el('qaNodeGroups');
      container.innerHTML = '';
      const groups = [
        {title: 'LLM 提到或采用的节点', rows: data.llm_mentioned_nodes || [], open: true},
        {title: '未被 LLM 采用的候选节点', rows: data.llm_excluded_nodes || [], open: false}
      ];
      groups.forEach(function(group) {
        if (!group.rows.length) return;
        const details = document.createElement('details');
        details.className = 'qa-node-group';
        details.open = group.open;
        const summary = document.createElement('summary');
        summary.textContent = group.title + ' · ' + group.rows.length;
        const chips = document.createElement('div');
        chips.className = 'qa-node-chips';
        group.rows.slice(0, 12).forEach(function(row) {
          const chip = document.createElement('button');
          chip.className = 'qa-node-chip';
          chip.textContent = short((row.title || row.node_id) + ' · ' + (row.kind || ''), 60);
          chip.title = row.text || row.node_id;
          chip.addEventListener('click', function() {
            const node = state.nodes.get(row.node_id);
            if (node) selectNode(node);
            else if (row.node_id) loadNeighborhood(row.node_id, false);
          });
          chips.appendChild(chip);
        });
        details.append(summary, chips);
        container.appendChild(details);
      });
    }

    function lineageRoleName(role) {
      if (role === 'ancestor') return '思想来源';
      if (role === 'descendant') return '下游影响';
      if (role === 'mixed') return '双向节点';
      return '起点论文';
    }
    async function runCitationLineage() {
      if (!state.selected || state.selected.node_type !== 'paper' || state.selected.aggregate) {
        toast('请先选择一篇论文');
        return;
      }
      const button = el('lineageRun');
      button.disabled = true;
      el('lineageResults').innerHTML = '<div class="loading"></div>';
      el('lineageSummary').textContent = '正在沿已核验引用边构建谱系…';
      try {
        const path = '/api/citation-lineage?paper_id=' + encodeURIComponent(state.selected.node_id) +
          '&direction=' + encodeURIComponent(el('lineageDirection').value) +
          '&depth=' + encodeURIComponent(el('lineageDepth').value) +
          '&branching=8&max_nodes=80';
        renderCitationLineage(await api(path));
      } catch (error) {
        el('lineageResults').innerHTML = '<div class="empty-list">谱系生成失败。</div>';
        el('lineageSummary').textContent = error.message;
        toast(error.message);
      } finally {
        button.disabled = false;
      }
    }
    function renderCitationLineage(data) {
      const summary = data.summary;
      const directionNames = {ancestors: '上溯', descendants: '下游', both: '双向'};
      resetGraph();
      state.schemaMode = false;
      state.lineageMode = true;
      el('lineageSummary').textContent =
        summary.nodes + ' 篇论文 · ' + summary.edges + ' 条直接引用 · ' +
        summary.ancestors + ' 个来源 · ' + summary.descendants + ' 个下游' +
        (summary.truncated ? ' · 已按上限截断' : '');
      const container = el('lineageResults');
      container.innerHTML = '';
      el('modeChip').textContent = '引用谱系 · ' +
        directionNames[data.parameters.direction] + ' · ' + data.parameters.depth + ' 层';
      const lineageGroups = new Map();
      data.nodes.forEach(function(row) {
        if (row.lineage_role === 'seed') return;
        const key = row.lineage_role + ':' + row.depth;
        if (!lineageGroups.has(key)) lineageGroups.set(key, []);
        lineageGroups.get(key).push(row);
      });
      lineageGroups.forEach(function(rows) {
        rows.sort(function(a, b) {
          const yearA = Number.isFinite(Number(a.year)) ? Number(a.year) : 9999;
          const yearB = Number.isFinite(Number(b.year)) ? Number(b.year) : 9999;
          return yearA - yearB || String(a.title || a.label).localeCompare(String(b.title || b.label), 'zh-CN');
        });
      });
      data.nodes.forEach(function(row) {
        const roleSign = row.lineage_role === 'ancestor' ? -1 :
          (row.lineage_role === 'descendant' ? 1 : 0);
        const group = lineageGroups.get(row.lineage_role + ':' + row.depth) || [row];
        const groupIndex = group.indexOf(row);
        const x = row.lineage_role === 'seed' ? 0 : roleSign * row.depth * 285;
        const y = row.lineage_role === 'seed' ? 0 :
          (groupIndex - (group.length - 1) / 2) * 132;
        const node = addNode({
          node_id: row.node_id, node_type: 'paper', label: row.title || row.label,
          title: row.title, year: row.year, source: row.source, source_url: row.source_url,
          lineage: true, lineage_role: row.lineage_role, central: row.lineage_role === 'seed'
        }, x, y);
        node.pinned = true;
      });
      const nodeEvidence = new Map();
      data.edges.forEach(function(edge) {
        if (!state.nodes.has(edge.source_id) || !state.nodes.has(edge.target_id)) return;
        addEdge({
          edge_id: edge.edge_id, source_id: edge.source_id, target_id: edge.target_id,
          relation_type: 'CITES', confidence: edge.confidence, lineage: true,
          raw_references: edge.raw_references, resolution_method: edge.resolution_method
        });
        if (!nodeEvidence.has(edge.source_id)) nodeEvidence.set(edge.source_id, edge);
        if (!nodeEvidence.has(edge.target_id)) nodeEvidence.set(edge.target_id, edge);
      });
      data.nodes.filter(function(row) { return row.lineage_role !== 'seed'; }).forEach(function(row) {
        const card = document.createElement('button');
        card.className = 'trace-card';
        const head = document.createElement('div');
        head.className = 'trace-head';
        const role = document.createElement('span');
        role.className = 'trace-year';
        role.textContent = lineageRoleName(row.lineage_role);
        const depth = document.createElement('span');
        depth.className = 'trace-score';
        depth.textContent = '第 ' + row.depth + ' 层 · ' + (row.year || '年份未知');
        head.append(role, depth);
        const title = document.createElement('div');
        title.className = 'trace-title';
        title.textContent = row.title || row.label;
        card.append(head, title);
        const evidence = nodeEvidence.get(row.node_id);
        if (evidence) {
          const citation = document.createElement('div');
          citation.className = 'trace-citation';
          citation.textContent = (evidence.resolution_method || '已核验引用') +
            ' · 置信度 ' + Number(evidence.confidence || 0).toFixed(2) +
            (evidence.raw_references && evidence.raw_references.length ?
              ' · ' + short(evidence.raw_references[0], 100) : '');
          card.appendChild(citation);
        }
        card.addEventListener('click', function() {
          const node = state.nodes.get(row.node_id);
          if (node) selectNode(node);
        });
        container.appendChild(card);
      });
      if (summary.nodes === 1) {
        container.innerHTML = '<div class="empty-list">当前方向和深度内暂无已核验引用边。</div>';
      }
      renderRelationFilters();
      updateGraphMeta();
      fitGraph();
      toast('引用谱系已生成；箭头保持论文实际引用方向。');
    }

    function nodeRadius(node) {
      if (node.aggregate) return 24 + Math.min(12, Math.log10((node.count || 1) + 1) * 4);
      if (node.central) return 16;
      return 9 + Math.min(7, Math.log2((node.degree || 1) + 1));
    }
    function visibleEdges() {
      return Array.from(state.edges.values()).filter(function(edge) {
        return !state.hiddenRelations.has(edge.relation_type) &&
          state.nodes.has(edge.source_id) && state.nodes.has(edge.target_id);
      });
    }
    function simulate() {
      const nodes = Array.from(state.nodes.values());
      const edges = visibleEdges();
      if (nodes.length < 260) {
        for (let i = 0; i < nodes.length; i++) {
          for (let j = i + 1; j < nodes.length; j++) {
            const a = nodes[i], b = nodes[j];
            let dx = b.x - a.x, dy = b.y - a.y;
            let distance2 = dx * dx + dy * dy + 18;
            const force = Math.min(1.8, 1350 / distance2);
            const length = Math.sqrt(distance2);
            dx /= length; dy /= length;
            if (!a.pinned && state.dragging !== a) { a.vx -= dx * force; a.vy -= dy * force; }
            if (!b.pinned && state.dragging !== b) { b.vx += dx * force; b.vy += dy * force; }
          }
        }
      }
      edges.forEach(function(edge) {
        const a = state.nodes.get(edge.source_id), b = state.nodes.get(edge.target_id);
        const dx = b.x - a.x, dy = b.y - a.y;
        const distance = Math.max(1, Math.hypot(dx, dy));
        const desired = state.schemaMode ? 190 : 115;
        const force = (distance - desired) * .0016;
        if (!a.pinned && state.dragging !== a) { a.vx += dx / distance * force; a.vy += dy / distance * force; }
        if (!b.pinned && state.dragging !== b) { b.vx -= dx / distance * force; b.vy -= dy / distance * force; }
      });
      nodes.forEach(function(node) {
        if (node.pinned || state.dragging === node) return;
        node.vx += -node.x * .00025;
        node.vy += -node.y * .00025;
        node.vx *= .88; node.vy *= .88;
        node.x += node.vx; node.y += node.vy;
      });
    }
    function drawArrow(a, b, edge) {
      const radius = nodeRadius(b);
      const dx = b.x - a.x, dy = b.y - a.y;
      const distance = Math.max(1, Math.hypot(dx, dy));
      const ux = dx / distance, uy = dy / distance;
      const endX = b.x - ux * (radius + 4), endY = b.y - uy * (radius + 4);
      const width = edge.aggregate ? Math.min(5, 1 + Math.log10((edge.count || 1) + 1)) : 1.1;
      ctx.strokeStyle = relationColor(edge.relation_type);
      ctx.globalAlpha = edge.aggregate ? .62 : .42;
      ctx.lineWidth = width;
      ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(endX, endY); ctx.stroke();
      const size = 5 + width;
      ctx.fillStyle = relationColor(edge.relation_type);
      ctx.beginPath();
      ctx.moveTo(endX, endY);
      ctx.lineTo(endX - ux * size - uy * size * .55, endY - uy * size + ux * size * .55);
      ctx.lineTo(endX - ux * size + uy * size * .55, endY - uy * size - ux * size * .55);
      ctx.closePath(); ctx.fill();
      if (state.schemaMode || edge.virtual && edge.relation_type !== 'ASSERTS') {
        ctx.globalAlpha = .82;
        ctx.fillStyle = '#91a4bc';
        ctx.font = '9px system-ui';
        ctx.textAlign = 'center';
        const edgeLabel = edge.signed_score === null || edge.signed_score === undefined ?
          edge.relation_type + ' · ' + formatter.format(edge.count || 0) :
          edge.relation_type + ' · ' + signedText(edge.signed_score);
        ctx.fillText(edgeLabel, (a.x + b.x) / 2, (a.y + b.y) / 2 - 5);
      }
    }
    function drawNode(node) {
      const radius = nodeRadius(node);
      const selected = state.selected && state.selected.node_id === node.node_id;
      const hovered = state.hovered && state.hovered.node_id === node.node_id;
      ctx.globalAlpha = 1;
      ctx.shadowColor = typeColor(node.node_type);
      ctx.shadowBlur = selected ? 24 : hovered ? 16 : 7;
      ctx.fillStyle = typeColor(node.node_type);
      ctx.beginPath(); ctx.arc(node.x, node.y, radius, 0, Math.PI * 2); ctx.fill();
      ctx.shadowBlur = 0;
      ctx.lineWidth = selected ? 3 : 1.4;
      ctx.strokeStyle = selected ? '#ffffff' : 'rgba(255,255,255,.45)';
      ctx.stroke();
      if (node.central && !selected) {
        ctx.strokeStyle = 'rgba(255,255,255,.22)';
        ctx.beginPath(); ctx.arc(node.x, node.y, radius + 5, 0, Math.PI * 2); ctx.stroke();
      }
      if (state.schemaMode || selected || hovered || state.zoom > 1.25 || state.nodes.size < 35) {
        const labelLimit = state.schemaMode ? 12 : (node.lineage ? 18 : 16);
        const labelText = short(node.label, labelLimit);
        const labelY = node.y + radius + 15;
        if (node.lineage) {
          ctx.font = '10px system-ui';
          const labelWidth = Math.min(150, ctx.measureText(labelText).width + 12);
          ctx.globalAlpha = .9;
          ctx.fillStyle = 'rgba(7, 20, 35, .88)';
          ctx.fillRect(node.x - labelWidth / 2, labelY - 11, labelWidth, 17);
          if (node.year) {
            ctx.fillStyle = '#91a4bc';
            ctx.font = '9px system-ui';
            ctx.fillText(String(node.year), node.x, node.y - radius - 8);
          }
        }
        ctx.globalAlpha = 1;
        ctx.fillStyle = '#e9f1fb';
        ctx.font = state.schemaMode ? '600 11px system-ui' : '10px system-ui';
        ctx.textAlign = 'center';
        ctx.fillText(labelText, node.x, labelY);
        if (node.aggregate) {
          ctx.fillStyle = '#7f94ae';
          ctx.font = '9px system-ui';
          ctx.fillText(formatter.format(node.count || 0), node.x, node.y + radius + 27);
        }
      }
    }
    function renderFrame() {
      simulate();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.save();
      ctx.translate(canvas.width / 2 + state.panX * state.dpr, canvas.height / 2 + state.panY * state.dpr);
      ctx.scale(state.zoom * state.dpr, state.zoom * state.dpr);
      visibleEdges().forEach(function(edge) {
        const a = state.nodes.get(edge.source_id), b = state.nodes.get(edge.target_id);
        if (a && b) drawArrow(a, b, edge);
      });
      Array.from(state.nodes.values()).forEach(drawNode);
      ctx.restore();
      ctx.globalAlpha = 1;
      requestAnimationFrame(renderFrame);
    }
    function resizeCanvas() {
      const rect = viewport.getBoundingClientRect();
      state.dpr = Math.min(2, window.devicePixelRatio || 1);
      state.width = rect.width; state.height = rect.height;
      canvas.width = Math.round(rect.width * state.dpr);
      canvas.height = Math.round(rect.height * state.dpr);
      canvas.style.width = rect.width + 'px'; canvas.style.height = rect.height + 'px';
    }
    function fitGraph() {
      const nodes = Array.from(state.nodes.values());
      if (!nodes.length) return;
      const xs = nodes.map(function(node) { return node.x; });
      const ys = nodes.map(function(node) { return node.y; });
      const horizontalPadding = state.lineageMode || state.walkMode ? 260 : 130;
      const verticalPadding = state.lineageMode || state.walkMode ? 190 : 130;
      const width = Math.max(180, Math.max.apply(null, xs) - Math.min.apply(null, xs) + horizontalPadding);
      const height = Math.max(140, Math.max.apply(null, ys) - Math.min.apply(null, ys) + verticalPadding);
      state.zoom = Math.max(.25, Math.min(1.25, Math.min(state.width / width, state.height / height)));
      const centerX = (Math.max.apply(null, xs) + Math.min.apply(null, xs)) / 2;
      const centerY = (Math.max.apply(null, ys) + Math.min.apply(null, ys)) / 2;
      state.panX = -centerX * state.zoom;
      state.panY = -centerY * state.zoom;
    }
    function pointerWorld(event) {
      const rect = canvas.getBoundingClientRect();
      const screenX = event.clientX - rect.left - rect.width / 2 - state.panX;
      const screenY = event.clientY - rect.top - rect.height / 2 - state.panY;
      return {x: screenX / state.zoom, y: screenY / state.zoom};
    }
    function hitNode(point) {
      const nodes = Array.from(state.nodes.values()).reverse();
      return nodes.find(function(node) {
        return Math.hypot(point.x - node.x, point.y - node.y) <= nodeRadius(node) + 6 / state.zoom;
      }) || null;
    }
    canvas.addEventListener('pointerdown', function(event) {
      canvas.setPointerCapture(event.pointerId);
      const point = pointerWorld(event);
      const node = hitNode(point);
      state.pointerStart = {x: event.clientX, y: event.clientY};
      state.lastPointer = {x: event.clientX, y: event.clientY};
      if (node) {
        state.dragging = node; node.pinned = true;
      } else state.panning = true;
      canvas.classList.add('dragging');
    });
    canvas.addEventListener('pointermove', function(event) {
      const point = pointerWorld(event);
      if (state.dragging) {
        state.dragging.x = point.x; state.dragging.y = point.y;
        state.dragging.vx = 0; state.dragging.vy = 0;
      } else if (state.panning && state.lastPointer) {
        state.panX += event.clientX - state.lastPointer.x;
        state.panY += event.clientY - state.lastPointer.y;
      } else {
        state.hovered = hitNode(point);
      }
      state.lastPointer = {x: event.clientX, y: event.clientY};
    });
    canvas.addEventListener('pointerup', function(event) {
      const moved = state.pointerStart ? Math.hypot(event.clientX - state.pointerStart.x, event.clientY - state.pointerStart.y) : 99;
      const clicked = state.dragging || hitNode(pointerWorld(event));
      if (moved < 5 && clicked) selectNode(clicked);
      state.dragging = null; state.panning = false; state.pointerStart = null; state.lastPointer = null;
      canvas.classList.remove('dragging');
    });
    canvas.addEventListener('dblclick', function(event) {
      const node = hitNode(pointerWorld(event));
      if (!node) return;
      if (node.aggregate) searchNodes('', node.node_type);
      else if (node.virtual && node.node_type === 'claim') selectNode(node);
      else loadNeighborhood(node.node_id, true);
    });
    canvas.addEventListener('wheel', function(event) {
      event.preventDefault();
      const factor = event.deltaY < 0 ? 1.12 : .89;
      state.zoom = Math.max(.2, Math.min(3.2, state.zoom * factor));
    }, {passive: false});

    el('searchForm').addEventListener('submit', function(event) {
      event.preventDefault();
      searchNodes(el('searchInput').value, el('typeSelect').value);
    });
    el('neo4jSearchButton').addEventListener('click', function() {
      searchNodes(el('searchInput').value, el('typeSelect').value, 'neo4j');
    });
    el('semanticSearchButton').addEventListener('click', function() {
      searchNodes(el('searchInput').value, 'paper', 'semantic');
    });
    el('overviewButton').addEventListener('click', showSchema);
    el('showAllRelations').addEventListener('click', function() {
      state.hiddenRelations.clear(); renderRelationFilters();
    });
    el('zoomIn').addEventListener('click', function() { state.zoom = Math.min(3.2, state.zoom * 1.2); });
    el('zoomOut').addEventListener('click', function() { state.zoom = Math.max(.2, state.zoom / 1.2); });
    el('fitButton').addEventListener('click', fitGraph);
    el('expandButton').addEventListener('click', function() {
      if (!state.selected) return;
      if (state.selected.aggregate) searchNodes('', state.selected.node_type);
      else loadNeighborhood(state.selected.node_id, true);
    });
    el('replaceButton').addEventListener('click', function() {
      if (state.selected) loadNeighborhood(state.selected.node_id, false);
    });
    el('relatedButton').addEventListener('click', loadRelated);
    el('claimButton').addEventListener('click', loadClaimRelations);
    el('tracePaperButton').addEventListener('click', function() {
      if (state.selected && state.selected.node_type === 'paper') {
        runOpinionTrace('', state.selected.node_id);
      }
    });
    el('reviewPaperButton').addEventListener('click', function() {
      if (state.selected && state.selected.node_type === 'paper') {
        runOpinionReview('', state.selected.node_id);
      }
    });
    el('traceForm').addEventListener('submit', function(event) {
      event.preventDefault();
      runOpinionTrace(el('traceInput').value.trim(), '');
    });
    el('reviewSubmit').addEventListener('click', function() {
      const query = el('traceInput').value.trim();
      if (!query) { toast('请先输入核心观点。'); return; }
      runOpinionReview(query, '');
    });
    el('qaForm').addEventListener('submit', function(event) {
      event.preventDefault();
      runQA();
    });
    el('lineageRun').addEventListener('click', runCitationLineage);
    el('copyButton').addEventListener('click', async function() {
      if (!state.selected) return;
      try { await navigator.clipboard.writeText(state.selected.node_id); toast('节点 ID 已复制'); }
      catch (_) { toast('复制失败，请手动复制'); }
    });
    window.addEventListener('resize', resizeCanvas);

    resizeCanvas();
    requestAnimationFrame(renderFrame);
    loadStats();
    setInterval(loadCitationPipelineStatus, 30000);
    showSchema();
  </script>
</body>
</html>
"""
