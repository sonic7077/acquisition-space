/* Pure-browser Markdown -> Markmap SVG tree builder (eliminates server-side Node markmap-cli). */
(function (global) {
  function parseOutlineMarkdown(mdText) {
    var lines = String(mdText || "").split(/\r?\n/);
    var root = { content: "核心主题", depth: 0, children: [] };
    var stack = [root];
    for (var i = 0; i < lines.length; i++) {
      var raw = lines[i].trim();
      if (!raw) continue;
      var m = raw.match(/^(#{1,6})\s+(.+)$/);
      var depth = 0;
      var text = "";
      if (m) {
        depth = m[1].length;
        text = m[2].trim();
      } else {
        var bm = raw.match(/^[-*+]\s+(.+)$/);
        if (!bm) continue;
        depth = Math.max(2, stack[stack.length - 1].depth + 1);
        text = bm[1].trim();
      }
      if (!text) continue;
      if (depth === 1 && root.children.length === 0 && root.content === "核心主题") {
        root.content = text;
        root.depth = 1;
        stack = [root];
        continue;
      }
      var node = { content: text, depth: depth, children: [] };
      while (stack.length > 1 && stack[stack.length - 1].depth >= depth) {
        stack.pop();
      }
      stack[stack.length - 1].children.push(node);
      stack.push(node);
    }
    return root;
  }

  function layoutTree(root) {
    var nodes = [];
    var links = [];
    var yCursor = 80;
    var rowGap = 72;
    var colGap = 280;
    var idSeq = 0;

    function visit(node, depth, parent) {
      var id = "mm-node-" + (++idSeq);
      var item = { id: id, text: node.content, depth: depth, x: 80 + depth * colGap, y: yCursor, children: [] };
      if (!node.children || node.children.length === 0) {
        item.y = yCursor;
        yCursor += rowGap;
      } else {
        var ys = [];
        for (var i = 0; i < node.children.length; i++) {
          var child = visit(node.children[i], depth + 1, item);
          item.children.push(child);
          ys.push(child.y);
        }
        item.y = (ys[0] + ys[ys.length - 1]) / 2;
      }
      nodes.push(item);
      if (parent) {
        links.push({ source: parent, target: item });
      }
      return item;
    }

    visit(root, 0, null);
    return { nodes: nodes, links: links, width: 1200, height: Math.max(720, yCursor + 80) };
  }

  global.__renderMarkmapFromMarkdown = function (svgEl, mdText, palette) {
    if (!svgEl) return null;
    var colors = (palette && palette.length) ? palette : ["#2563EB", "#059669", "#D97706", "#DC2626", "#7C3AED"];
    var root = parseOutlineMarkdown(mdText);
    var laid = layoutTree(root);
    var ns = "http://www.w3.org/2000/svg";
    svgEl.setAttribute("viewBox", "0 0 " + laid.width + " " + laid.height);
    while (svgEl.firstChild) svgEl.removeChild(svgEl.firstChild);

    var gRoot = document.createElementNS(ns, "g");
    gRoot.setAttribute("class", "markmap-root");
    svgEl.appendChild(gRoot);

    for (var i = 0; i < laid.links.length; i++) {
      var lk = laid.links[i];
      var path = document.createElementNS(ns, "path");
      var midX = (lk.source.x + lk.target.x) / 2;
      var d = "M" + lk.source.x + "," + lk.source.y + " C" + midX + "," + lk.source.y + " " + midX + "," + lk.target.y + " " + lk.target.x + "," + lk.target.y;
      path.setAttribute("d", d);
      path.setAttribute("fill", "none");
      path.setAttribute("stroke", colors[lk.target.depth % colors.length]);
      path.setAttribute("stroke-width", lk.target.depth <= 1 ? "3" : "2");
      path.setAttribute("class", "markmap-link");
      gRoot.appendChild(path);
    }

    for (var j = 0; j < laid.nodes.length; j++) {
      var nd = laid.nodes[j];
      var g = document.createElementNS(ns, "g");
      g.setAttribute("class", "markmap-node");
      g.setAttribute("data-depth", String(nd.depth));
      g.setAttribute("data-path", nd.id);
      g.setAttribute("transform", "translate(" + nd.x + "," + nd.y + ")");

      var circ = document.createElementNS(ns, "circle");
      circ.setAttribute("r", nd.depth === 0 ? "7" : "5");
      circ.setAttribute("fill", colors[nd.depth % colors.length]);
      g.appendChild(circ);

      var txt = document.createElementNS(ns, "text");
      txt.setAttribute("x", "14");
      txt.setAttribute("y", "5");
      txt.setAttribute("font-size", nd.depth === 0 ? "22" : (nd.depth === 1 ? "18" : "15"));
      txt.setAttribute("font-weight", nd.depth <= 1 ? "700" : "500");
      txt.setAttribute("fill", "#0F172A");
      txt.textContent = nd.text;
      g.appendChild(txt);

      gRoot.appendChild(g);
    }
    return laid;
  };
})(typeof window !== "undefined" ? window : globalThis);
