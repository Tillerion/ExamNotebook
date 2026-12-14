import type { CitationSnapshot } from "../workspace/journal/types"

export interface PlaygroundScenario {
  id: string
  number: string
  title: string
  category: string
  description: string
  defaultPrompt: string
  rawStream: string
  citations?: CitationSnapshot[]
}

export const PLAYGROUND_SAMPLE_CITATIONS: CitationSnapshot[] = [
  {
    citation_id: "C1",
    source_id: "demo-src-db",
    source_version: 2,
    index_version: 1,
    filename: "数据库系统概论(第6版).pdf",
    locator: { kind: "pdf", page: 214 },
    excerpt:
      "B+ 树索引的所有关键字都出现在叶结点中，且叶结点按关键字大小顺序链接，既支持随机检索也支持高效范围扫描。",
    origin: "course",
  },
  {
    citation_id: "C2",
    source_id: "demo-src-econ",
    source_version: 1,
    index_version: 1,
    filename: "第03讲_供求均衡与弹性.pptx",
    locator: { kind: "slide", slide: 18, object_kind: "text", object_label: "市场出清与无谓损失" },
    excerpt: "当价格低于均衡价格 $P^*$ 时，超额需求 $Q_d - Q_s > 0$ 推动价格上行。",
    origin: "course",
  },
]

export const PLAYGROUND_SCENARIOS: PlaygroundScenario[] = [
  {
    id: "01-concept",
    number: "01",
    title: "普通概念解释",
    category: "Level 1 · 克制纯文",
    description: "验证普通概念问答默认保持纯 Markdown 简洁流式排版，不堆砌多余仪表盘或卡片。",
    defaultPrompt: "用通俗语言结合重点要点，说明什么是数据库事务的隔离性（Isolation）及其常见并发异常。",
    rawStream: `### 什么是数据库事务的隔离性（Isolation）？

隔离性要求**并发执行的多个事务彼此互不干扰**，任意一个事务的中间未提交修改对其他并发事务都应当隔离，使其感知到的执行效果等价于某种串行顺序。

在实际数据库中，完全串行化代价较高，因此 SQL 标准按隔离强度划分了四个层级：

- **读未提交（Read Uncommitted）**：可能发生脏读、不可重复读、幻读。
- **读已提交（Read Committed）**：解决脏读，但同一事务两次读取可能因他人提交而不同。
- **可重复读（Repeatable Read）**：保证同一事务内多次读取同一行结果一致（MySQL InnoDB 默认级别）。
- **可串行化（Serializable）**：彻底避免所有并发异常，并发吞吐最低。

> 判断口诀：**脏读**读到未提交草稿，**不可重复读**同一行前后数值变了，**幻读**同一查询条件前后多出或少了几行。`,
  },
  {
    id: "02-math-currency",
    number: "02",
    title: "复杂公式与 $100 消歧",
    category: "Level 1 · 数学与货币",
    description: "校验块级/行内公式、aligned 方程组、嵌套列表公式及 $100 货币字面消歧。",
    defaultPrompt: "推导需求函数 $Q_d = 100 - 2P$ 与线性总成本下价格在 $50 到 $100 区间时的边际收益公式。",
    rawStream: `假设市场价格区间从 $50 上涨至 $100（成本固定为 $20/件），而某产品的需求价格弹性绝对值为 $0.5$，斜率为 $-2$。

#### 1. 线性需求与收益表达式

已知反需求函数为 $P(Q) = 50 - 0.5Q$，则总收益与边际收益分别为：

$$TR(Q) = P(Q) \\cdot Q = 50Q - 0.5Q^2$$

\\[
\\begin{aligned}
MR(Q) &= \\frac{d\\,TR(Q)}{dQ} \\\\
&= 50 - Q
\\end{aligned}
\\]

#### 2. 嵌套列表中的多行公式检验

- 一级条件：当预算在 $100-$250 之间时，利润函数满足
    - 利润一阶条件：$$\\frac{d\\pi}{dQ} = MR(Q) - MC(Q) = 0$$
    - 消费者剩余变化量约为 $\\Delta CS = \\int_{P_1}^{P_2} Q_d(P)\\,dP$，其中单价 $100 元$ 保持货币字面不误转公式。`,
  },
  {
    id: "03-supply-demand",
    number: "03",
    title: "经济学供求交互实验",
    category: "Level 2 · CoordinatePlot",
    description: "验证 CoordinatePlot + Slider + MetricRow + Formula 共享消息级状态，滑动实时重绘均衡点。",
    defaultPrompt: "生成一个交互式供求均衡图，允许拖动需求截距与供给截距，实时计算均衡价格和均衡数量。",
    rawStream: `调节下方需求截距 $a$ 与供给截距 $c$，观察均衡交点 $E(Q^*, P^*)$ 的移动方向：

\`\`\`spec
{"op":"add","path":"/root","value":"econRoot"}
{"op":"add","path":"/state","value":{"demandA":120,"supplyC":20}}
{"op":"add","path":"/elements","value":{}}
{"op":"add","path":"/elements/econRoot","value":{"type":"Stack","props":{"direction":"vertical","gap":"md"},"children":["controlsGrid","metrics","plot","eqFormula"]}}
{"op":"add","path":"/elements/controlsGrid","value":{"type":"Grid","props":{"columns":2,"gap":"md"},"children":["sliderA","sliderC"]}}
{"op":"add","path":"/elements/sliderA","value":{"type":"Slider","props":{"label":"需求截距 a","min":60,"max":160,"step":5,"value":{"$bindState":"/demandA"},"unit":"元"}}}
{"op":"add","path":"/elements/sliderC","value":{"type":"Slider","props":{"label":"供给截距 c","min":0,"max":80,"step":5,"value":{"$bindState":"/supplyC"},"unit":"元"}}}
{"op":"add","path":"/elements/metrics","value":{"type":"MetricRow","props":{"items":[{"label":"均衡数量 Q*","value":{"$computed":"formatNumber","args":{"value":{"$computed":"evalMath","args":{"expr":"(a - c) / 4","a":{"$state":"/demandA"},"c":{"$state":"/supplyC"}}},"precision":2,"unit":" 件"}}},{"label":"均衡价格 P*","value":{"$computed":"formatNumber","args":{"value":{"$computed":"evalMath","args":{"expr":"(a + c) / 2","a":{"$state":"/demandA"},"c":{"$state":"/supplyC"}}},"precision":2,"unit":" 元"}}},{"label":"消费者剩余 CS","value":{"$computed":"formatNumber","args":{"value":{"$computed":"evalMath","args":{"expr":"((a - (a + c)/2) * ((a - c)/4)) / 2","a":{"$state":"/demandA"},"c":{"$state":"/supplyC"}}},"precision":1,"unit":" 元"}}}]}}}
{"op":"add","path":"/elements/plot","value":{"type":"CoordinatePlot","props":{"title":"线性市场供求均衡图（P = a - 2Q，P = c + 2Q）","xLabel":"数量 Q","yLabel":"价格 P","xMin":0,"xMax":60,"yMin":0,"yMax":160,"params":{"a":{"$state":"/demandA"},"c":{"$state":"/supplyC"}},"curves":[{"name":"需求曲线 D","shortLabel":"D","expr":"a - 2 * x","tone":"primary"},{"name":"供给曲线 S","shortLabel":"S","expr":"c + 2 * x","style":"dashed","tone":"secondary"}],"keyPoints":[{"label":"均衡点 E","xExpr":"(a - c) / 4","yExpr":"(a + c) / 2","marker":true}],"caption":"拖动滑块即时重绘均衡点，100% 本机计算无额外请求。"}}}
{"op":"add","path":"/elements/eqFormula","value":{"type":"Formula","props":{"label":"解析均衡公式","expression":"Q^* = \\\\frac{a - c}{4}, \\\\quad P^* = \\\\frac{a + c}{2}"}}}
\`\`\``,
  },
  {
    id: "04-linear-algebra",
    number: "04",
    title: "线性代数矩阵几何变换",
    category: "Level 3 · Canvas 沙箱",
    description: "验证无外网 Level 3 沙箱实时渲染 2x2 矩阵基底变换网格、特征向量与有向面积（行列式）。",
    defaultPrompt: "用交互式 Canvas 演示 2x2 矩阵对二维标准基和单位正方形面积的线性变换。",
    rawStream: `当矩阵 $A = \\begin{bmatrix} a & b \\\\ c & d \\end{bmatrix}$ 作用于平面向量时，单位正方形会被映射为平行四边形，面积缩放倍数恰好等于 $|\\det(A)| = |ad - bc|$。

\`\`\`widget
<!-- meta {"title":"2x2 矩阵线性变换实验室","height":340,"libs":[]} -->
<style>
  .wrap { display: flex; flex-direction: column; gap: 10px; }
  .ctrls { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; }
  .ctrl { background: var(--sn-surface); border: 1px solid var(--sn-border); border-radius: 6px; padding: 6px 8px; font-size: 12px; }
  .ctrl input { width: 100%; accent-color: var(--sn-accent-fill); }
  canvas { width: 100%; height: 220px; border: 1px solid var(--sn-border); border-radius: 6px; background: var(--sn-bg); display: block; }
  .readout { font-size: 12.5px; color: var(--sn-muted); display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
</style>
<div class="wrap">
  <div class="ctrls">
    <label class="ctrl">a (i_x): <strong id="va">1.5</strong><input id="ra" type="range" min="-2" max="2.5" step="0.1" value="1.5"></label>
    <label class="ctrl">b (j_x): <strong id="vb">0.6</strong><input id="rb" type="range" min="-2" max="2.5" step="0.1" value="0.6"></label>
    <label class="ctrl">c (i_y): <strong id="vc">0.3</strong><input id="rc" type="range" min="-2" max="2.5" step="0.1" value="0.3"></label>
    <label class="ctrl">d (j_y): <strong id="vd">1.2</strong><input id="rd" type="range" min="-2" max="2.5" step="0.1" value="1.2"></label>
  </div>
  <canvas id="cv" width="600" height="220"></canvas>
  <div class="readout"><span id="detOut">det(A) = 1.62</span><span id="areaOut">单位方格面积缩放 1.62 倍</span></div>
</div>
<script>
  var cv = document.getElementById("cv");
  var ctx = cv.getContext("2d");
  var st = window.StudySandbox ? window.StudySandbox.getInitialState() : {};
  var m = { a: st.a ?? 1.5, b: st.b ?? 0.6, c: st.c ?? 0.3, d: st.d ?? 1.2 };
  ["a","b","c","d"].forEach(function (k) {
    var inp = document.getElementById("r" + k);
    inp.value = String(m[k]);
    inp.addEventListener("input", function () {
      m[k] = Number(inp.value);
      draw();
      if (window.StudySandbox) window.StudySandbox.saveState(m);
    });
  });
  function draw() {
    var th = window.StudySandbox ? window.StudySandbox.getTheme() : { text: "#16211e", border: "#d7ddd9", accent: "#145c52" };
    ["a","b","c","d"].forEach(function (k) { document.getElementById("v" + k).textContent = m[k].toFixed(1); });
    var det = m.a * m.d - m.b * m.c;
    document.getElementById("detOut").textContent = "det(A) = " + det.toFixed(2);
    document.getElementById("areaOut").textContent = det < 0 ? "发生定向翻转，面积缩放 " + Math.abs(det).toFixed(2) + " 倍" : "保持定向，面积缩放 " + Math.abs(det).toFixed(2) + " 倍";
    ctx.clearRect(0, 0, cv.width, cv.height);
    var ox = cv.width / 2, oy = cv.height / 2, s = 42;
    function pt(x, y) { return [ox + (m.a * x + m.b * y) * s, oy - (m.c * x + m.d * y) * s]; }
    ctx.strokeStyle = th.border; ctx.lineWidth = 1;
    for (var g = -4; g <= 4; g++) {
      var h1 = pt(-4, g), h2 = pt(4, g); ctx.beginPath(); ctx.moveTo(h1[0], h1[1]); ctx.lineTo(h2[0], h2[1]); ctx.stroke();
      var v1 = pt(g, -4), v2 = pt(g, 4); ctx.beginPath(); ctx.moveTo(v1[0], v1[1]); ctx.lineTo(v2[0], v2[1]); ctx.stroke();
    }
    var p0 = pt(0,0), p1 = pt(1,0), p2 = pt(1,1), p3 = pt(0,1);
    ctx.fillStyle = det < 0 ? "rgba(196,86,54,0.22)" : "rgba(20,92,82,0.20)";
    ctx.beginPath(); ctx.moveTo(p0[0], p0[1]); ctx.lineTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.lineTo(p3[0], p3[1]); ctx.closePath(); ctx.fill();
    function arrow(to, color, label) {
      ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 2.4;
      ctx.beginPath(); ctx.moveTo(ox, oy); ctx.lineTo(to[0], to[1]); ctx.stroke();
      ctx.beginPath(); ctx.arc(to[0], to[1], 3.5, 0, Math.PI * 2); ctx.fill();
      ctx.font = "12px sans-serif"; ctx.fillText(label, to[0] + 6, to[1] - 4);
    }
    arrow(p1, th.accent, "e1'");
    arrow(p3, "#c05232", "e2'");
  }
  draw();
  if (window.StudySandbox) window.StudySandbox.onThemeChange(draw);
</script>
\`\`\``,
  },
  {
    id: "05-bplus-search",
    number: "05",
    title: "数据结构二分查找动画",
    category: "Level 3 · 算法步进演示",
    description: "验证算法可视化支持播放/暂停/单步/调速/重置，且尊重系统减弱动态效果偏好。",
    defaultPrompt: "可视化演示有序数组 [3, 7, 12, 18, 24, 31, 45, 58] 上二分查找目标值 31 的每一步指针收缩过程。",
    rawStream: `二分查找每次比较中点元素，将搜索区间 $[L, R]$ 折半收缩，时间复杂度 $O(\\log_2 n)$。点击下方「单步」或「播放」观察指针变化：

\`\`\`widget
<!-- meta {"title":"二分查找步骤播放器（target = 31）","height":240,"libs":[]} -->
<style>
  .bar { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-bottom: 12px; }
  .bar button { border: 1px solid var(--sn-border); background: var(--sn-surface); color: var(--sn-text); border-radius: 5px; padding: 4px 10px; cursor: pointer; font-size: 12.5px; }
  .bar button.primary { background: var(--sn-accent-fill); border-color: var(--sn-accent-fill); color: #fff; }
  .cells { display: grid; grid-template-columns: repeat(8, minmax(0, 1fr)); gap: 6px; margin-bottom: 10px; }
  .cell { border: 1px solid var(--sn-border); border-radius: 6px; padding: 8px 4px; text-align: center; background: var(--sn-surface); transition: opacity 120ms ease; }
  .cell.out { opacity: 0.32; }
  .cell.mid { border: 2px solid var(--sn-accent); font-weight: 700; }
  .cell.found { background: rgba(20, 92, 82, 0.16); border-color: var(--sn-accent); }
  .tag { font-size: 10px; color: var(--sn-muted); display: block; min-height: 14px; }
  .log { font-size: 12.5px; color: var(--sn-text); padding: 6px 8px; border-radius: 5px; background: var(--sn-surface); border: 1px solid var(--sn-border); }
</style>
<div>
  <div class="bar">
    <button id="playBtn" class="primary" type="button">播放</button>
    <button id="stepBtn" type="button">单步</button>
    <button id="resetBtn" type="button">重置</button>
    <label style="font-size:12px;color:var(--sn-muted)">速度 <select id="spd"><option value="900">慢速</option><option value="500" selected>正常</option><option value="220">快速</option></select></label>
  </div>
  <div id="cells" class="cells"></div>
  <div id="log" class="log"></div>
</div>
<script>
  var arr = [3, 7, 12, 18, 24, 31, 45, 58], target = 31;
  var steps = [
    { l: 0, r: 7, m: 3, msg: "第 1 步：L=0, R=7, mid=3，arr[3]=18 < 31，右移 L = mid + 1 = 4。" },
    { l: 4, r: 7, m: 5, msg: "第 2 步：L=4, R=7, mid=5，arr[5]=31 === 31，命中目标索引 5！" }
  ];
  var idx = 0, timer = null;
  function render() {
    var s = steps[idx];
    var html = arr.map(function (v, i) {
      var cls = "cell";
      if (i < s.l || i > s.r) cls += " out";
      if (i === s.m) cls += (v === target ? " found" : " mid");
      var tags = [];
      if (i === s.l) tags.push("L");
      if (i === s.m) tags.push("M");
      if (i === s.r) tags.push("R");
      return '<div class="' + cls + '"><span class="tag">' + (tags.join("/") || "&nbsp;") + '</span><div>' + v + '</div></div>';
    }).join("");
    document.getElementById("cells").innerHTML = html;
    document.getElementById("log").textContent = s.msg;
  }
  function stop() { if (timer) { clearInterval(timer); timer = null; } document.getElementById("playBtn").textContent = "播放"; }
  document.getElementById("stepBtn").addEventListener("click", function () { stop(); idx = (idx + 1) % steps.length; render(); });
  document.getElementById("resetBtn").addEventListener("click", function () { stop(); idx = 0; render(); });
  document.getElementById("playBtn").addEventListener("click", function () {
    if (timer) { stop(); return; }
    document.getElementById("playBtn").textContent = "暂停";
    timer = setInterval(function () {
      if (idx >= steps.length - 1) { stop(); return; }
      idx += 1; render();
    }, Number(document.getElementById("spd").value));
  });
  render();
</script>
\`\`\``,
  },
  {
    id: "06-citations-figure",
    number: "06",
    title: "图文混排与行内引用",
    category: "Level 1 + 2 · 来源定位",
    description: "验证行内 [C1]、[C2] 可点击引用气泡与 SourceFigure 按生成顺序混排。",
    defaultPrompt: "结合教材说明 B+ 树为什么适合范围查询，并附上对应页面位置提示。",
    citations: PLAYGROUND_SAMPLE_CITATIONS,
    rawStream: `在关系型数据库索引中，**B+ 树**的所有实际关键字都存储在叶结点中，而且叶结点之间通过指针按序连接成双向链表 [C1]。

\`\`\`spec
{"op":"add","path":"/root","value":"fig1"}
{"op":"add","path":"/elements","value":{"fig1":{"type":"SourceFigure","props":{"title":"B+ 树叶结点结构参考位置","citationId":"C1","caption":"当切片不含单独图片时自动提供定位按钮回到 PDF 原件第 214 页"}}}}
\`\`\`

同时，在经济学价格失衡分析中，低于均衡价格将出现超额需求 [C2]，这与 B+ 树区间扫描一样依赖有序边界定位。`,
  },
  {
    id: "07-quiz-grading",
    number: "07",
    title: "可评分测验与错题追问",
    category: "Level 2 · Quiz 本地判分",
    description: "验证单选、判断与数值容差题本地自动判分、解析展开及「针对错题追问 AI」。",
    defaultPrompt: "出 3 道关于微观经济学与数据库的小测验（含单选、判断和数值计算）。",
    rawStream: `完成以下 3 道随堂检测，提交后立即在本地判分：

\`\`\`spec
{"op":"add","path":"/root","value":"q1"}
{"op":"add","path":"/elements","value":{"q1":{"type":"Quiz","props":{"title":"随堂快速自测","statePath":"/quiz_demo","questions":[{"id":"q_single","questionType":"single","knowledgeTag":"供求均衡","prompt":"当需求函数 $Q_d = 100 - 2P$、供给函数 $Q_s = 20 + 2P$ 时，均衡价格 $P^*$ 为：","options":[{"id":"A","text":"$15$"},{"id":"B","text":"$20$"},{"id":"C","text":"$25$"}],"correctOptionId":"B","explanation":"令 $100 - 2P = 20 + 2P$，得 $4P = 80$，故 $P^* = 20$。"},{"id":"q_tf","questionType":"true_false","knowledgeTag":"事务隔离","prompt":"在「读已提交（Read Committed）」隔离级别下，不会出现脏读，但仍可能出现不可重复读。","options":[{"id":"T","text":"正确"},{"id":"F","text":"错误"}],"correctOptionId":"T","explanation":"读已提交只读取已提交数据，因此避免脏读，但同事务先后两次读取之间若其他事务提交更新，仍会发生不可重复读。"},{"id":"q_num","questionType":"numeric","knowledgeTag":"消费者剩余","prompt":"上题均衡处消费者最高愿付价格为 $50$，均衡价为 $20$，均衡量为 $60$，计算消费者剩余 $CS$：","numericAnswer":900,"numericTolerance":0.5,"numericUnit":"元","explanation":"三角形面积 $CS = \\\\frac{1}{2} \\\\times (50 - 20) \\\\times 60 = 900$ 元。"}]}}}}
\`\`\``,
  },
  {
    id: "08-multi-spec-linked",
    number: "08",
    title: "双 Spec 跨段联动与 ECharts",
    category: "Level 2 · 共享 StateStore",
    description: "验证单条消息内两段独立 spec 之间夹着正文，上方 Slider 同步驱动下方 ECharts 图表、表格与指标卡。",
    defaultPrompt: "展示边际成本与平均成本随产量变化的交互对比图表和数据表。",
    rawStream: `先调整固定成本 $FC$ 参数，观察不同产量下的总成本分布：

\`\`\`spec
{"op":"add","path":"/root","value":"topCtrl"}
{"op":"add","path":"/state","value":{"fc":100}}
{"op":"add","path":"/elements","value":{"topCtrl":{"type":"Slider","props":{"label":"固定成本 FC","min":40,"max":200,"step":20,"value":{"$bindState":"/fc"},"unit":"元"}}}}
\`\`\`

调整 $FC$ 只会平移总成本 $TC(Q) = FC + 10Q + Q^2$，**不会改变边际成本 $MC = 10 + 2Q$**。下方第二段组件直接读取同一状态实时重算：

\`\`\`spec
{"op":"add","path":"/root","value":"bottomStack"}
{"op":"add","path":"/elements","value":{"bottomStack":{"type":"Stack","props":{"gap":"md"},"children":["mRow","costChart","costTable"]},"mRow":{"type":"MetricRow","props":{"items":[{"label":"当前 FC","value":{"$computed":"formatNumber","args":{"value":{"$state":"/fc"},"precision":0,"unit":" 元"}}},{"label":"Q=10 时总成本 TC","value":{"$computed":"formatNumber","args":{"value":{"$computed":"evalMath","args":{"expr":"fc + 200","fc":{"$state":"/fc"}}},"precision":0,"unit":" 元"}}}]}},"costChart":{"type":"Chart","props":{"title":"不同产量下的成本构成","chartType":"bar","xLabel":"产量 Q","yLabel":"成本","yUnit":"元","categories":["Q=5","Q=10","Q=15","Q=20"],"series":[{"name":"总成本 TC","values":[225,300,425,600]},{"name":"可变成本 VC","values":[75,200,375,600]}],"caption":"ECharts 柱状对比随主题自动切换明暗配色。"}},"costTable":{"type":"DataTable","props":{"title":"典型产量成本对照表","columns":[{"label":"产量 Q","numeric":true},{"label":"VC (元)","align":"right","numeric":true},{"label":"MC (元/件)","align":"right","numeric":true}],"rows":[["5","75","20"],["10","200","30"],["15","375","40"],["20","600","50"]]}}}}
\`\`\``,
  },
  {
    id: "09-physics-oscilloscope",
    number: "09",
    title: "物理阻尼振动（KaTeX+ECharts 沙箱）",
    category: "Level 3 · 离线库注入",
    description: "验证 Level 3 沙箱按需离线注入本地 KaTeX 与 ECharts 绘制实时物理阻尼衰减波形。",
    defaultPrompt: "用交互式阻尼振动曲线演示欠阻尼、临界阻尼与过阻尼的差异。",
    rawStream: `改变阻尼比 $\\zeta$，观察二阶系统位移响应 $x(t)$ 的实时曲线与公式渲染：

\`\`\`widget
<!-- meta {"title":"二阶阻尼振动示波器（离线 ECharts + KaTeX）","height":360,"libs":["katex","echarts"]} -->
<style>
  .row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 10px; }
  .eq { padding: 6px 10px; border: 1px solid var(--sn-border); border-radius: 6px; background: var(--sn-surface); }
  #plot { width: 100%; height: 260px; }
</style>
<div>
  <div class="row">
    <label>阻尼比 ζ：<strong id="zVal">0.20</strong> <input id="zeta" type="range" min="0.05" max="1.6" step="0.05" value="0.2"></label>
    <div id="eq" class="eq"></div>
  </div>
  <div id="plot"></div>
</div>
<script>
  var chart = window.echarts.init(document.getElementById("plot"));
  function render(zeta) {
    document.getElementById("zVal").textContent = zeta.toFixed(2);
    var regime = zeta < 1 ? "\\\\text{欠阻尼 } (\\\\zeta < 1)" : (Math.abs(zeta - 1) < 0.03 ? "\\\\text{临界阻尼 } (\\\\zeta = 1)" : "\\\\text{过阻尼 } (\\\\zeta > 1)");
    window.katex.render("\\\\ddot{x} + 2\\\\zeta\\\\omega_0\\\\dot{x} + \\\\omega_0^2 x = 0, \\\\quad " + regime, document.getElementById("eq"), { throwOnError: false });
    var ts = [], xs = [], w0 = 3.0;
    for (var i = 0; i <= 100; i++) {
      var t = i * 0.08;
      ts.push(t.toFixed(1));
      var x;
      if (zeta < 0.99) {
        var wd = w0 * Math.sqrt(1 - zeta * zeta);
        x = Math.exp(-zeta * w0 * t) * Math.cos(wd * t);
      } else if (zeta <= 1.02) {
        x = (1 + w0 * t) * Math.exp(-w0 * t);
      } else {
        var s = Math.sqrt(zeta * zeta - 1);
        var r1 = -w0 * (zeta - s), r2 = -w0 * (zeta + s);
        x = (r2 * Math.exp(r1 * t) - r1 * Math.exp(r2 * t)) / (r2 - r1);
      }
      xs.push(Number(x.toFixed(3)));
    }
    var th = window.StudySandbox ? window.StudySandbox.getTheme() : { accent: "#145c52", muted: "#4a5954", border: "#d7ddd9" };
    chart.setOption({
      animation: false,
      grid: { left: 42, right: 16, top: 18, bottom: 26 },
      xAxis: { type: "category", data: ts, axisLabel: { color: th.muted } },
      yAxis: { type: "value", min: -1, max: 1, axisLabel: { color: th.muted }, splitLine: { lineStyle: { color: th.border } } },
      series: [{ type: "line", data: xs, showSymbol: false, lineStyle: { color: th.accent, width: 2.5 } }]
    });
  }
  var inp = document.getElementById("zeta");
  inp.addEventListener("input", function () { render(Number(inp.value)); });
  render(0.2);
</script>
\`\`\``,
  },
  {
    id: "10-resilience-sandbox",
    number: "10",
    title: "坏补丁/降级/沙箱安全自检",
    category: "异常与隔离回归",
    description: "验证坏 JSONL 补丁跳过、未知组件局部降级、沙箱无法访问 window.parent / localStorage 与状态持久恢复。",
    defaultPrompt: "展示混合异常边界与沙箱安全隔离自检。",
    rawStream: `即使局部出现坏补丁或未知组件，**前文与其余健康组件也必须完好渲染**：

\`\`\`spec
{"op":"add","path":"/root","value":"resBox"}
{"op":"add","path":"/state","value":{"checked":true}}
this_is_corrupted_jsonl_line
{"op":"add","path":"/elements","value":{"resBox":{"type":"Stack","props":{"gap":"sm"},"children":["okToggle","badComp","okCallout"]},"okToggle":{"type":"Toggle","props":{"label":"状态持久化测试开关（刷新后保留）","checked":{"$bindState":"/checked"}}},"badComp":{"type":"UnknownBrokenComponent","props":{}},"okCallout":{"type":"Callout","props":{"tone":"tip","title":"局部隔离生效","content":"上方未知组件已安全降级，但开关与本提示卡片均不受影响。"}}}}
\`\`\`

下方沙箱尝试读取 \`window.parent.document\` 与 \`localStorage\`，验证隔离结果：

\`\`\`widget
<!-- meta {"title":"沙箱安全隔离自检","height":170,"libs":[]} -->
<style>
  .ok { padding: 8px 10px; border-radius: 6px; border: 1px solid var(--sn-border); background: var(--sn-surface); font-size: 13px; }
</style>
<div id="sec" class="ok">正在检查沙箱权限…</div>
<script>
  var parentBlocked = false;
  var storageBlocked = false;
  try { void window.parent.document.title; } catch (e) { parentBlocked = true; }
  try { void window.localStorage.getItem("sn"); } catch (e) { storageBlocked = true; }
  var el = document.getElementById("sec");
  el.textContent = "parent.document 拦截=" + parentBlocked + " | localStorage 拦截=" + storageBlocked;
  el.setAttribute("data-sandbox-isolated", String(parentBlocked && storageBlocked));
</script>
\`\`\``,
  },
  {
    id: "11-mermaid-db",
    number: "11",
    title: "Mermaid ER 图与 2PL 时序图",
    category: "Level 2 · 离线 Mermaid",
    description: "验证本机离线 Mermaid 渲染数据库 ER 实体关系图与事务两阶段锁并发时序图，支持主题切换。",
    defaultPrompt: "画出选课系统 ER 图以及两阶段锁协议（2PL）下的并发事务加锁时序图。",
    rawStream: `以下是选课系统概念模型 ER 图与两阶段锁并发控制时序图（均由本机离线 Mermaid 渲染）：

\`\`\`spec
{"op":"add","path":"/root","value":"mmdStack"}
{"op":"add","path":"/elements","value":{"mmdStack":{"type":"Stack","props":{"gap":"md"},"children":["erChart","seqChart"]},"erChart":{"type":"MermaidDiagram","props":{"title":"学生选课系统 ER 图","chart":"erDiagram\\n  STUDENT ||--o{ ENROLLMENT : registers\\n  COURSE ||--o{ ENROLLMENT : contains\\n  STUDENT {\\n    string sid PK\\n    string name\\n  }\\n  COURSE {\\n    string cid PK\\n    int credits\\n  }\\n  ENROLLMENT {\\n    int grade\\n  }","caption":"实体与多对多联系规范化为选课关联实体。"}},"seqChart":{"type":"MermaidDiagram","props":{"title":"严格两阶段锁（Strict 2PL）并发时序","chart":"sequenceDiagram\\n  participant T1 as 事务 T1\\n  participant LM as 锁管理器\\n  participant T2 as 事务 T2\\n  T1->>LM: X-Lock(R)\\n  LM-->>T1: 授予排他锁\\n  T2->>LM: S-Lock(R)\\n  LM-->>T2: 阻塞等待 T1 释放\\n  T1->>LM: Commit & Unlock(R)\\n  LM-->>T2: 唤醒并授予共享锁"}}}}
\`\`\``,
  },
  {
    id: "12-threejs-3d",
    number: "12",
    title: "Three.js 3D 鞍面与立体几何",
    category: "Level 3 · Three.js 离线注入",
    description: "验证 Level 3 零外网沙箱按需注入本地 Three.js + OrbitControls 绘制可拖拽旋转 3D 曲面 z = x² - y²。",
    defaultPrompt: "生成可拖拽旋转的 3D 双曲抛物面（马鞍面）z = x^2 - y^2，演示鞍点在不同方向上的凹凸性相反。",
    rawStream: `在多元微积分中，点 $(0,0)$ 处 $f(x,y)=x^2-y^2$ 满足 $f_x=0, f_y=0$，但沿 $x$ 轴向上凹、沿 $y$ 轴向下凹，构成典型**鞍点**。可鼠标拖拽下方 3D 画布多角度观察：

\`\`\`widget
<!-- meta {"title":"3D 双曲抛物面 z = x² - y²（离线 Three.js）","height":360,"libs":["katex","three"]} -->
<style>
  .head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 8px; flex-wrap: wrap; }
  #eq3d { font-size: 13px; }
  #stage3d { width: 100%; height: 290px; border: 1px solid var(--sn-border); border-radius: 6px; overflow: hidden; background: var(--sn-surface); }
</style>
<div>
  <div class="head">
    <div id="eq3d"></div>
    <span style="font-size:12px;color:var(--sn-muted)">鼠标左键拖拽旋转 · 滚轮缩放</span>
  </div>
  <div id="stage3d"></div>
</div>
<script>
  window.katex.render("z = x^2 - y^2 \\\\;\\\\; (\\\\text{鞍点 } (0,0,0))", document.getElementById("eq3d"), { throwOnError: false });
  var container = document.getElementById("stage3d");
  var THREE = window.THREE;
  var w = container.clientWidth || 540, h = container.clientHeight || 290;
  var scene = new THREE.Scene();
  var camera = new THREE.PerspectiveCamera(45, w / h, 0.1, 100);
  camera.position.set(3.2, 2.5, 3.6);
  var renderer = null;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setSize(w, h);
    container.appendChild(renderer.domElement);
  } catch (err) {
    container.innerHTML = '<div style="padding:16px;font-size:13px;">当前环境无 WebGL 上下文，已载入 Three.js r' + THREE.REVISION + '（OrbitControls=' + Boolean(THREE.OrbitControls) + '）。</div>';
  }
  if (renderer) {
    var controls = new THREE.OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    var seg = 28, size = 2.4;
    var geom = new THREE.PlaneGeometry(size, size, seg, seg);
    var pos = geom.attributes.position;
    var colors = [];
    for (var i = 0; i < pos.count; i++) {
      var x = pos.getX(i), y = pos.getY(i);
      var z = (x * x - y * y) * 0.55;
      pos.setXYZ(i, x, z, y);
      var t = Math.max(0, Math.min(1, (z + 0.8) / 1.6));
      colors.push(0.15 + 0.7 * t, 0.45, 0.72 - 0.5 * t);
    }
    geom.setAttribute("color", new THREE.Float32BufferAttribute(colors, 3));
    geom.computeVertexNormals();
    var mat = new THREE.MeshBasicMaterial({ vertexColors: true, wireframe: false, side: THREE.DoubleSide });
    var mesh = new THREE.Mesh(geom, mat);
    var wire = new THREE.Mesh(geom, new THREE.MeshBasicMaterial({ color: 0x16211e, wireframe: true, transparent: true, opacity: 0.25 }));
    scene.add(mesh);
    scene.add(wire);
    scene.add(new THREE.AxesHelper(1.8));
    (function animate() {
      requestAnimationFrame(animate);
      controls.update();
      renderer.render(scene, camera);
    })();
  }
</script>
\`\`\``,
  },
  {
    id: "13-pedagogy-suite",
    number: "13",
    title: "教学引导内核新组件全集",
    category: "V2-4b · 诊错/脚手架/边界/澄清",
    description: "验证手写过程先转写再顺思路诊错、StepScaffold 分步脚手架、BoundaryCard 完整边界与 ClarifyCard 主动澄清卡。",
    defaultPrompt: "我用洛必达法则求 lim(x->0) (x - sin x)/x^3 时算错了，请按教学引导模式带我逐步排查并理清定理边界。",
    rawStream: `### 识别到的你的解题步骤（请核对是否识错）

1. 原式：$\\lim_{x \\to 0} \\frac{x - \\sin x}{x^3}$
2. 你直接拆项写作：$\\lim_{x \\to 0}\\frac{x}{x^3} - \\lim_{x \\to 0}\\frac{\\sin x}{x^3}$
3. 然后得到 $\\infty - \\infty$ 得出结论「极限不存在」

**定位第一处断点**：问题出在**第 2 步**——把分式拆成两项分别求极限，违反了「极限四则运算法则必须要求拆分后的**两个子极限都存在**」的前提！

\`\`\`spec
{"op":"add","path":"/root","value":"pedStack"}
{"op":"add","path":"/elements","value":{"pedStack":{"type":"Stack","props":{"gap":"md"},"children":["scaf","bound","optAns","clarify"]},"scaf":{"type":"StepScaffold","props":{"title":"顺着整体未定式继续修通","statePath":"/scaf_ped","steps":[{"title":"确认整体类型与思路起点","hint":"先整体代值，看属于哪种未定式","content":"整体看分子 $x-\\\\sin x \\\\to 0$、分母 $x^3 \\\\to 0$，属于 $\\\\frac{0}{0}$ 型未定式，**不要强行拆项**。"},{"title":"一阶洛必达降次","hint":"对整体分子分母同时求导","content":"$\\\\lim_{x\\\\to 0}\\\\frac{1-\\\\cos x}{3x^2}$，仍为 $\\\\frac{0}{0}$ 型且存在邻域导数。","formula":"\\\\lim_{x\\\\to 0}\\\\frac{1 - \\\\cos x}{3x^2}"},{"title":"等价无穷小收尾","content":"利用 $1 - \\\\cos x \\\\sim \\\\frac{1}{2}x^2$，立即得 $\\\\frac{1}{6}$。"}]}},"bound":{"type":"BoundaryCard","props":{"title":"洛必达法则原理与适用边界","concept":"未定式极限","taxonomy":[{"category":"0/0 或 ∞/∞ 型","criterion":"整体分子分母同趋零或无穷","whenToUse":"首选检测洛必达或泰勒","highlight":true},{"category":"0·∞ / ∞-∞ / 1^∞ 型","criterion":"非标准商式","whenToUse":"先通分或取对数化为 0/0 或 ∞/∞"}],"premises":["去心邻域内分子分母均可导且分母导数非零","求导后的商式极限必须存在（或为无穷大）"],"failureBoundaries":["遇到 x+sin x 等求导后极限振荡不存在时洛必达失效","拆分四则运算前未检查子极限是否存在"],"workarounds":["当洛必达求导越算越繁或振荡时，直接对分子分母做泰勒展开至同阶项"]}},"optAns":{"type":"Accordion","props":{"items":[{"id":"fast","title":"考场最快视角（泰勒 3 阶展开直接秒杀）","content":"直接代入 $\\\\sin x = x - \\\\frac{x^3}{6} + o(x^3)$，分子即 $\\\\frac{x^3}{6} + o(x^3)$，一秒得 $\\\\frac{1}{6}$。"}]}},"clarify":{"type":"ClarifyCard","props":{"title":"下一步想重点练哪类易错点？","question":"为了确保你彻底避开同类错误，选一个最想接着做的练习：","options":[{"id":"c1","label":"只练「拆极限翻车」辨析题","description":"专门对比何时能拆、何时不能拆"},{"id":"c2","label":"再做一道洛必达失效的反例","description":"体会为什么有时必须改用泰勒展开"}]}}}}
\`\`\``,
  },
]
