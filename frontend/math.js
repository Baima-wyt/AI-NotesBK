/*!
 * MathLite —— 轻量 LaTeX 渲染器（零依赖、离线可用）
 *
 * 为什么不用 KaTeX/MathJax：商业化部署要求"零外部 CDN、可离线"，而完整
 * KaTeX 包（含字体）体积大且需要下载构建产物。MathLite 覆盖备考题目中
 * 99% 的常见写法：分数、根式、上下标、希腊字母、积分/求和、矩阵/分段函数、
 * 向量/横线、常用关系符。
 *
 * 输出为安全的 HTML 字符串：所有文本都经过转义，只插入本模块生成的标签。
 * 解析失败时优雅降级为原文，绝不抛异常影响页面渲染。
 *
 * 用法：
 *   MathLite.rich(text)          // 渲染含 $...$/$$...$$/\(...\)/\[...\] 的整段文本
 *   MathLite.renderTex(tex, true) // 只渲染一段公式
 */
(function (root) {
  "use strict";

  var GREEK = {
    alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε", varepsilon: "ε",
    zeta: "ζ", eta: "η", theta: "θ", vartheta: "ϑ", iota: "ι", kappa: "κ",
    lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", pi: "π", varpi: "ϖ", rho: "ρ",
    varrho: "ϱ", sigma: "σ", varsigma: "ς", tau: "τ", upsilon: "υ", phi: "φ",
    varphi: "ϕ", chi: "χ", psi: "ψ", omega: "ω",
    Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π",
    Sigma: "Σ", Upsilon: "Υ", Phi: "Φ", Psi: "Ψ", Omega: "Ω",
  };

  var SYMBOLS = {
    pm: "±", mp: "∓", times: "×", div: "÷", cdot: "·", ast: "∗", star: "⋆",
    circ: "∘", bullet: "•", leq: "≤", le: "≤", geq: "≥", ge: "≥", neq: "≠",
    ne: "≠", approx: "≈", sim: "∼", simeq: "≃", equiv: "≡", propto: "∝",
    ll: "≪", gg: "≫", infty: "∞", partial: "∂", nabla: "∇", sum: "∑",
    prod: "∏", int: "∫", oint: "∮", iint: "∬", iiint: "∭",
    to: "→", rightarrow: "→", leftarrow: "←", leftrightarrow: "↔",
    Rightarrow: "⇒", Leftarrow: "⇐", Leftrightarrow: "⇔", mapsto: "↦",
    uparrow: "↑", downarrow: "↓", updownarrow: "↕",
    in: "∈", notin: "∉", ni: "∋", subset: "⊂", supset: "⊃",
    subseteq: "⊆", supseteq: "⊇", cup: "∪", cap: "∩", emptyset: "∅",
    varnothing: "∅", setminus: "∖", forall: "∀", exists: "∃", neg: "¬",
    land: "∧", lor: "∨", wedge: "∧", vee: "∨", oplus: "⊕", otimes: "⊗",
    angle: "∠", perp: "⊥", parallel: "∥", triangle: "△", square: "□",
    degree: "°", therefore: "∴", because: "∵", cdots: "⋯", ldots: "…",
    dots: "…", vdots: "⋮", ddots: "⋱", prime: "′", backslash: "\\",
    langle: "⟨", rangle: "⟩", lfloor: "⌊", rfloor: "⌋", lceil: "⌈",
    rceil: "⌉", lbrace: "{", rbrace: "}", hbar: "ℏ", ell: "ℓ",
    Re: "ℜ", Im: "ℑ", aleph: "ℵ", S: "§", P: "¶", copyright: "©",
    checkmark: "✓", degreeC: "℃", percent: "%",
  };

  var FUNCS = {
    sin: "sin", cos: "cos", tan: "tan", cot: "cot", sec: "sec", csc: "csc",
    arcsin: "arcsin", arccos: "arccos", arctan: "arctan", sinh: "sinh",
    cosh: "cosh", tanh: "tanh", log: "log", ln: "ln", lg: "lg", exp: "exp",
    lim: "lim", limsup: "lim sup", liminf: "lim inf", max: "max", min: "min",
    sup: "sup", inf: "inf", det: "det", dim: "dim", ker: "ker", deg: "deg",
    gcd: "gcd", lcm: "lcm", mod: "mod", bmod: "mod", Pr: "Pr", arg: "arg",
    hom: "hom", sgn: "sgn",
  };

  var SPACES = {
    ",": "\u2009", ";": "\u2005", ":": "\u2004", "!": "", " ": " ",
    quad: "\u2003", qquad: "\u2003\u2003", enspace: "\u2002",
    thinspace: "\u2009", medspace: "\u2005", thickspace: "\u2005",
  };

  // 单字符命令（转义字符）
  var ESCAPED = { "{": "{", "}": "}", "%": "%", "$": "$", "_": "_", "&": "&",
                  "#": "#", "\\": " " };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function renderTex(src, display) {
    try {
      var html = makeParser(String(src == null ? "" : src))();
      if (display) return '<span class="math math-display">' + html + "</span>";
      return '<span class="math">' + html + "</span>";
    } catch (e) {
      return '<span class="math math-broken">' + esc(src) + "</span>";
    }
  }

  function makeParser(tex, depth) {
    depth = depth || 0;
    var i = 0;
    var len = tex.length;

    function parseGroup(stop) {
      var out = "";
      while (i < len) {
        var c = tex[i];
        if (stop && stop.indexOf(c) >= 0) break;
        if (c === "\\") {
          out += parseCommand();
          continue;
        }
        if (c === "{") {
          i++;
          out += '<span class="m-grp">' + parseGroup("}") + "</span>";
          if (tex[i] === "}") i++;
          continue;
        }
        if (c === "^" || c === "_") {
          i++;
          var node = parseAtom();
          out += (c === "^" ? '<sup class="m-sup">' : '<sub class="m-sub">') + node +
                 (c === "^" ? "</sup>" : "</sub>");
          continue;
        }
        if (c === "}") { i++; continue; }
        if (c === "&") { i++; out += '<span class="m-colsep"></span>'; continue; }
        if (c === "~") { i++; out += "&nbsp;"; continue; }
        if (c === "\n" || c === "\r") { i++; continue; }
        out += esc(c);
        i++;
      }
      return out;
    }

    function skipSpaces() {
      while (i < len && (tex[i] === " " || tex[i] === "\t" || tex[i] === "\n")) i++;
    }

    function parseAtom() {
      skipSpaces();
      if (i >= len) return "";
      var c = tex[i];
      if (c === "{") {
        i++;
        var inner = parseGroup("}");
        if (tex[i] === "}") i++;
        return inner;
      }
      if (c === "\\") return parseCommand();
      if (c === "}") { i++; return ""; }
      i++;
      return esc(c);
    }

    function readRawGroup() {
      skipSpaces();
      if (tex[i] !== "{") {
        if (i >= len) return "";
        var ch = tex[i];
        i++;
        return ch;
      }
      i++;
      var depthBrace = 1;
      var start = i;
      while (i < len && depthBrace > 0) {
        if (tex[i] === "{") depthBrace++;
        else if (tex[i] === "}") depthBrace--;
        i++;
      }
      return tex.slice(start, i - 1);
    }

    function parseEnv(name) {
      var endTag = "\\end{" + name + "}";
      var idx = tex.indexOf(endTag, i);
      var body = idx >= 0 ? tex.slice(i, idx) : tex.slice(i);
      i = idx >= 0 ? idx + endTag.length : len;
      var rows = body.split(/\\\\/);
      var rendered = rows.map(function (row) {
        return row.split("&").map(function (cell) {
          return makeParser(cell, depth + 1)();
        });
      });
      var isCases = name === "cases";
      var bracketOpen = "", bracketClose = "";
      if (name === "pmatrix") { bracketOpen = "("; bracketClose = ")"; }
      else if (name === "bmatrix") { bracketOpen = "["; bracketClose = "]"; }
      else if (name === "vmatrix") { bracketOpen = "|"; bracketClose = "|"; }
      else if (name === "Bmatrix") { bracketOpen = "{"; bracketClose = "}"; }

      var rowsHtml = rendered.map(function (cells) {
        return '<span class="m-row">' + cells.map(function (h) {
          return '<span class="m-cell">' + h + "</span>";
        }).join("") + "</span>";
      }).join("");

      if (isCases) {
        return '<span class="m-env m-cases"><span class="m-brace">{</span>' +
               '<span class="m-rows">' + rowsHtml + "</span></span>";
      }
      if (bracketOpen) {
        return '<span class="m-env m-matrix"><span class="m-brace">' + esc(bracketOpen) +
               '</span><span class="m-rows">' + rowsHtml + '</span><span class="m-brace">' +
               esc(bracketClose) + "</span></span>";
      }
      // aligned / array / gathered 等：按行排布，不画括号
      return '<span class="m-env m-aligned"><span class="m-rows">' + rowsHtml + "</span></span>";
    }

    function parseCommand() {
      i++; // 跳过反斜杠
      if (i >= len) return "";
      var c = tex[i];
      if (c === "\\") { i++; return '<br class="m-br">'; }  // \\ 换行
      if (ESCAPED[c] !== undefined) { i++; return esc(ESCAPED[c]); }

      var name = "";
      if (/[A-Za-z]/.test(c)) {
        while (i < len && /[A-Za-z]/.test(tex[i])) { name += tex[i]; i++; }
      } else {
        i++;
        return esc(c);
      }

      if (name === "frac" || name === "dfrac" || name === "tfrac" || name === "cfrac") {
        var num = parseAtom();
        var den = parseAtom();
        return '<span class="m-frac"><span class="m-num">' + num +
               '</span><span class="m-den">' + den + "</span></span>";
      }
      if (name === "sqrt") {
        skipSpaces();
        var index = "";
        if (tex[i] === "[") {
          var close = tex.indexOf("]", i);
          if (close > i) {
            index = makeParser(tex.slice(i + 1, close), depth + 1)();
            i = close + 1;
          }
        }
        var rad = parseAtom();
        var idxHtml = index ? '<span class="m-root-index">' + index + "</span>" : "";
        return '<span class="m-sqrt">' + idxHtml +
               '<span class="m-radical">√</span><span class="m-radicand">' + rad + "</span></span>";
      }
      if (name === "text" || name === "textrm" || name === "mbox" || name === "mathrm" ||
          name === "mathbf" || name === "mathit" || name === "mathsf" || name === "mathtt" ||
          name === "mathcal" || name === "mathbb" || name === "mathfrak" ||
          name === "boldsymbol" || name === "operatorname" || name === "mbox") {
        var raw = readRawGroup();
        var cls = name === "mathbf" || name === "boldsymbol" ? "m-bold"
          : name === "mathit" ? "m-italic"
          : name === "mathcal" || name === "mathfrak" ? "m-script"
          : name === "mathbb" ? "m-double"
          : "m-text";
        return '<span class="' + cls + '">' + esc(raw) + "</span>";
      }
      if (name === "left" || name === "right" || name === "middle") {
        skipSpaces();
        if (tex[i] === ".") { i++; return ""; }
        if (tex[i] === "\\") return parseCommand();
        var d = tex[i] || "";
        i++;
        return '<span class="m-delim">' + esc(d) + "</span>";
      }
      if (name === "big" || name === "Big" || name === "bigg" || name === "Bigg" ||
          name === "bigl" || name === "bigr" || name === "Bigl" || name === "Bigr") {
        skipSpaces();
        if (tex[i] === "\\") return parseCommand();
        var d2 = tex[i] || "";
        i++;
        return '<span class="m-delim">' + esc(d2) + "</span>";
      }
      if (name === "overline" || name === "bar" || name === "widehat" || name === "hat" ||
          name === "vec" || name === "dot" || name === "ddot" || name === "tilde" ||
          name === "widetilde" || name === "underline" || name === "overrightarrow" ||
          name === "overleftarrow") {
        var body = parseAtom();
        var cls2 = "m-accent m-" + name;
        var mark = name === "vec" ? "→"
          : name === "overrightarrow" ? "→"
          : name === "overleftarrow" ? "←"
          : name === "bar" || name === "overline" ? "‾"
          : name === "hat" || name === "widehat" ? "^"
          : name === "tilde" || name === "widetilde" ? "~"
          : name === "dot" ? "·" : name === "ddot" ? "··" : "";
        if (name === "underline") {
          return '<span class="m-underline">' + body + "</span>";
        }
        if (name === "overline" || name === "bar") {
          return '<span class="m-overline">' + body + "</span>";
        }
        if (name === "overrightarrow" || name === "overleftarrow") {
          return '<span class="m-overarrow">' + body + "</span>";
        }
        return '<span class="' + cls2 + '"><span class="m-mark">' + esc(mark) +
               "</span>" + body + "</span>";
      }
      if (name === "begin") {
        var env = readRawGroup().trim();
        return parseEnv(env);
      }
      if (name === "end") { readRawGroup(); return ""; }
      if (SPACES[name] !== undefined) return SPACES[name];
      if (GREEK[name] !== undefined) return '<span class="m-greek">' + GREEK[name] + "</span>";
      if (SYMBOLS[name] !== undefined) return '<span class="m-op">' + esc(SYMBOLS[name]) + "</span>";
      if (FUNCS[name] !== undefined) return '<span class="m-func">' + esc(FUNCS[name]) + "</span>";
      if (name === "limits" || name === "displaystyle" || name === "textstyle" ||
          name === "scriptstyle" || name === "nonumber" || name === "notag" ||
          name === "label" || name === "tag") {
        if (name === "label" || name === "tag") readRawGroup();
        return "";
      }
      if (name === "phantom" || name === "hphantom" || name === "vphantom") {
        readRawGroup();
        return "";
      }
      if (name === "color" || name === "textcolor" || name === "colorbox") {
        readRawGroup();
        return parseAtom();
      }
      if (name === "not") {
        return '<span class="m-not">' + parseAtom() + "</span>";
      }
      if (name === "quad" || name === "qquad") return SPACES[name];
      // 未知命令：显示为原文（不吞内容）
      return '<span class="m-unknown">\\' + esc(name) + "</span>";
    }

    return function () {
      if (depth > 40) return esc(tex);
      return parseGroup(null);
    };
  }

  /** 轻量 Markdown（粗体 / 行内代码 / 换行），与公式互不干扰 */
  function formatText(text) {
    var s = esc(text);
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    s = s.replace(/\n/g, "<br>");
    return s;
  }

  // 单行公式要求首尾非空白，避免把 "价格 $5 和 $10" 这类文本误判为公式
  var MATH_RE = /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\$((?:[^\s$][^$\n]*?[^\s$])|[^\s$])\$|\\\(([\s\S]+?)\\\)/g;

  function rich(text) {
    if (text == null) return "";
    var src = String(text);
    var out = "";
    var pos = 0;
    var m;
    MATH_RE.lastIndex = 0;
    while ((m = MATH_RE.exec(src))) {
      out += formatText(src.slice(pos, m.index));
      var display = m[1] !== undefined || m[2] !== undefined;
      var tex = m[1] !== undefined ? m[1] : m[2] !== undefined ? m[2] : m[3] !== undefined ? m[3] : m[4];
      out += renderTex(tex, display);
      pos = m.index + m[0].length;
    }
    out += formatText(src.slice(pos));
    return out;
  }

  /** 纯文本摘要（去掉公式定界符，用于列表预览） */
  function plain(text, max) {
    var s = String(text == null ? "" : text)
      .replace(/\$\$([\s\S]+?)\$\$/g, "$1")
      .replace(/\$([^$\n]+?)\$/g, "$1")
      .replace(/\\\(([\s\S]+?)\\\)/g, "$1")
      .replace(/\s+/g, " ")
      .trim();
    if (max && s.length > max) s = s.slice(0, max) + "…";
    return s;
  }

  var api = { rich: rich, renderTex: renderTex, plain: plain, esc: esc };
  root.MathLite = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
