/* The app's line charts: one drawing routine, so every chart has the same
   scale, spacing and hover readout. Panels are stacked and share the time axis;
   two measures never share one scale. */
(function (global) {
  'use strict';
  var A = global.API;

  /* Round axis steps (1, 2, 2.5 or 5 times a power of ten) inside [lo, hi]. */
  function ticks(lo, hi, count) {
    if (!(hi > lo)) { return [lo]; }
    var rough = (hi - lo) / Math.max(1, count);
    var power = Math.pow(10, Math.floor(Math.log10(rough)));
    var step = [1, 2, 2.5, 5, 10].map(function (m) { return m * power; })
      .filter(function (s) { return s >= rough * 0.999; })[0];
    var out = [];
    for (var i = Math.ceil(lo / step - 1e-9); i * step <= hi + step * 1e-9; i++) {
      out.push(Number((i * step).toPrecision(12)));
    }
    return out;
  }

  /* How many decimals it takes to write these axis values exactly. */
  function places(values) {
    return Math.max.apply(null, [].concat(values).map(function (v) { return (String(v).split('.')[1] || '').length; }));
  }

  /* A row's small trend line: points are [day, return %]. Starts at zero, and
     each line has its own scale (the numbers beside it carry the comparison). */
  function spark(points) {
    if (!points || points.length < 2) { return ''; }
    var W = 76, H = 26, PAD = 4;
    var values = points.map(function (p) { return p[1]; });
    var lo = Math.min.apply(null, values.concat(0)), hi = Math.max.apply(null, values.concat(0));
    var span = hi - lo || 1, mid = hi === lo;
    function x(i) { return PAD + i / (values.length - 1) * (W - 2 * PAD); }
    function y(v) { return mid ? H / 2 : H - PAD - (v - lo) / span * (H - 2 * PAD); }
    var last = values.length - 1;
    var text = 'Return since ' + A.day(points[0][0]) + ': low ' + A.signedPct(lo, 1) + ', high ' + A.signedPct(hi, 1) +
      ', now ' + A.signedPct(values[last], 1);
    return '<svg class="spark" width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + text + '">' +
      '<title>' + text + '</title>' +
      '<line class="zero" x1="0" x2="' + W + '" y1="' + y(0).toFixed(1) + '" y2="' + y(0).toFixed(1) + '"/>' +
      '<polyline points="' + values.map(function (v, i) { return x(i).toFixed(1) + ',' + y(v).toFixed(1); }).join(' ') + '"/>' +
      '<circle cx="' + x(last).toFixed(1) + '" cy="' + y(values[last]).toFixed(1) + '" r="2.5"/></svg>';
  }

  /* Charts are drawn at their real pixel width, so text never shrinks on a
     phone, and redrawn when that width changes. */
  var watcher = null;
  function render(el, options) {
    el._chart = options;
    draw(el);
    if (!watcher && global.ResizeObserver) {
      watcher = new ResizeObserver(function (entries) {
        entries.forEach(function (entry) {
          var node = entry.target;
          if (node._chart && node.clientWidth && node.clientWidth !== node._width) { draw(node); }
        });
      });
    }
    if (watcher) { watcher.observe(el); }
  }

  function clear(el, html) {
    el._chart = null;
    if (watcher) { watcher.unobserve(el); }
    el.innerHTML = html;
  }

  /* options: label (for screen readers), count, xText(i), tip(i) -> [value, detail...],
     events: [{i, color, label}],
     panels: [{height, values, color, lo, hi, format(value, decimals), base (area down to this value),
               name, tickCount, levels: [{value, label}]}] */
  function draw(el) {
    var o = el._chart, W = Math.max(260, el.clientWidth || 720);
    el._width = el.clientWidth;
    var GAP = 26, TOP = 10, LEFT = 6;
    var axes = o.panels.map(function (p) { return ticks(p.lo, p.hi, p.tickCount || 4); });
    var decimals = axes.map(places);
    var widest = Math.max.apply(null, o.panels.map(function (p, k) {
      return Math.max.apply(null, axes[k].map(function (t) { return p.format(t, decimals[k]).length; }));
    }));
    var right = W - (widest * 6.7 + 14);
    function x(i) { return o.count === 1 ? right : LEFT + i / (o.count - 1) * (right - LEFT); }

    var top = TOP, firstTop, plotBottom, body = [], dots = [];
    o.panels.forEach(function (p, k) {
      if (p.name) { top += 14; }
      var bottom = top + p.height;
      function y(v) { return bottom - (v - p.lo) / (p.hi - p.lo) * p.height; }
      if (p.name) { body.push('<text class="pname" x="0" y="' + (top - 10) + '">' + A.escapeHtml(p.name) + '</text>'); }
      axes[k].forEach(function (t) {
        var ty = y(t).toFixed(1);
        body.push('<line class="grid' + (t === p.base ? ' base' : '') + '" x1="0" x2="' + right + '" y1="' + ty + '" y2="' + ty + '"/>' +
          '<text x="' + W + '" y="' + (y(t) + 4).toFixed(1) + '" text-anchor="end">' + A.escapeHtml(p.format(t, decimals[k])) + '</text>');
      });
      var used = [];
      (p.levels || []).slice().sort(function (a, b) { return b.value - a.value; }).forEach(function (level) {
        var ly = y(level.value);
        body.push('<line class="level" x1="0" x2="' + right + '" y1="' + ly.toFixed(1) + '" y2="' + ly.toFixed(1) + '"><title>' +
          A.escapeHtml(level.label + ' ' + p.format(level.value, 2)) + '</title></line>');
        if (used.every(function (u) { return Math.abs(u - ly) > 14; })) {
          used.push(ly);
          body.push('<text class="lname" x="2" y="' + (ly - 4).toFixed(1) + '">' + A.escapeHtml(level.label) + '</text>');
        }
      });
      var line = p.values.map(function (v, i) { return A.isNum(v) ? x(i).toFixed(1) + ',' + y(v).toFixed(1) : null; }).filter(Boolean);
      if (A.isNum(p.base) && line.length > 1) {
        body.push('<polygon points="' + line[0].split(',')[0] + ',' + y(p.base).toFixed(1) + ' ' + line.join(' ') + ' ' +
          line[line.length - 1].split(',')[0] + ',' + y(p.base).toFixed(1) + '" fill="' + p.color + '" opacity=".1"/>');
      }
      body.push('<polyline points="' + line.join(' ') + '" fill="none" stroke="' + p.color + '" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>');
      if (line.length) {
        var end = line[line.length - 1].split(',');
        dots.push('<circle class="ring" cx="' + end[0] + '" cy="' + end[1] + '" r="4" fill="' + p.color + '"/>');
      }
      (o.events || []).forEach(function (event) {
        var ex = x(event.i).toFixed(1);
        body.push('<line x1="' + ex + '" x2="' + ex + '" y1="' + top + '" y2="' + bottom + '" stroke="' + event.color +
          '" stroke-width="1.5" opacity=".7"><title>' + A.escapeHtml(event.label) + '</title></line>');
      });
      if (k === 0) { firstTop = top; }
      plotBottom = bottom;
      top = bottom + GAP;
    });
    var H = plotBottom + (o.xText ? 24 : 8);

    if (o.xText) {
      var slots = Math.min(o.count - 1, Math.max(1, Math.floor((right - LEFT) / 110))), previous = null;
      for (var s = 0; s <= slots; s++) {
        var i = slots ? Math.round(s / slots * (o.count - 1)) : 0, text = o.xText(i);
        if (text === previous) { continue; }
        previous = text;
        body.push('<text x="' + (s === 0 ? 0 : x(i)).toFixed(1) + '" y="' + (plotBottom + 18) + '" text-anchor="' +
          (s === 0 ? 'start' : (s === slots ? 'end' : 'middle')) + '">' + A.escapeHtml(text) + '</text>');
      }
    }

    el.classList.add('chart-wrap');
    el.innerHTML = '<svg class="chart" width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" role="img" tabindex="0" aria-label="' +
      A.escapeHtml(o.label) + '">' + body.join('') + '<line class="cross" y1="' + firstTop + '" y2="' + plotBottom + '" visibility="hidden"/>' +
      dots.join('') + '</svg><div class="chart-tip" aria-live="polite" hidden></div>';

    var svg = el.firstChild, tip = el.lastChild, cross = svg.querySelector('.cross'), at = o.count - 1;
    function show(i) {
      at = Math.max(0, Math.min(o.count - 1, i));
      cross.setAttribute('x1', x(at)); cross.setAttribute('x2', x(at)); cross.setAttribute('visibility', 'visible');
      tip.textContent = '';
      o.tip(at).forEach(function (part, k) {
        var node = document.createElement(k ? 'span' : 'b');
        node.textContent = part;
        tip.appendChild(node);
      });
      tip.hidden = false;
      var half = tip.offsetWidth / 2;
      tip.style.left = Math.max(half, Math.min(W - half, x(at))).toFixed(0) + 'px';
    }
    function hide() { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); }
    svg.onpointermove = svg.onpointerdown = function (event) {
      var ratio = (event.clientX - svg.getBoundingClientRect().left - LEFT) / (right - LEFT);
      show(Math.round(ratio * (o.count - 1)));
    };
    svg.onpointerleave = svg.onblur = hide;
    svg.onkeydown = function (event) {
      if (event.key === 'Escape') { hide(); return; }
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') { return; }
      event.preventDefault();
      show(tip.hidden ? at : at + (event.key === 'ArrowLeft' ? -1 : 1));
    };
  }

  global.Charts = { ticks: ticks, places: places, spark: spark, render: render, clear: clear };
})(window);
