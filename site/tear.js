// Tear-off calendar: as you scroll, the top page rips off and the next hook shows.
(function () {
  var tear = document.querySelector('.tear');
  if (!tear) return;
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return; // keep the sideways list

  var pages = Array.prototype.slice.call(tear.querySelectorAll('.page'));
  var word = tear.querySelector('.tear-word span');
  var caption = tear.querySelector('.tear-caption');
  var legend = Array.prototype.slice.call(tear.querySelectorAll('.tear-legend li'));
  var n = pages.length;
  var captions = {
    cover: "Hookday turns what's happening in India into ideas for your brand.",
    occasion: 'Festivals, national days and awareness days, with the right date for every state.',
    trend: 'Searches and videos rising on Google and YouTube, caught while they still matter.',
    industry: 'Budget, regulator and industry news, turned into posts your audience understands.',
    brand: 'Your launches, anniversaries and offers, planned around everything else.',
    end: 'One calendar for all of it, ready every Monday.'
  };

  tear.classList.add('live');
  pages.forEach(function (p, i) { p.style.zIndex = String(n - i + 1); });

  function hex(c) { c = c.replace('#', ''); return [0, 2, 4].map(function (i) { return parseInt(c.substr(i, 2), 16); }); }
  var colors = pages.map(function (p) { return hex(p.dataset.bg); });
  function mix(a, b, t) { return 'rgb(' + a.map(function (v, i) { return Math.round(v + (b[i] - v) * t); }).join(',') + ')'; }

  var active = -1, ticking = false;

  function setActive(i) {
    if (i === active) return;
    active = i;
    var p = pages[i];
    tear.style.setProperty('--fg', p.dataset.ink === 'dark' ? '#1a1714' : '#ffffff');
    word.classList.add('swap');
    setTimeout(function () { word.innerHTML = p.dataset.word; word.classList.remove('swap'); }, 180);
    caption.textContent = captions[p.dataset.kind] || '';
    legend.forEach(function (li) { li.classList.toggle('on', li.dataset.kind === p.dataset.kind); });
  }

  function update() {
    ticking = false;
    var rect = tear.getBoundingClientRect();
    var total = tear.offsetHeight - window.innerHeight;
    var f = Math.min(Math.max(-rect.top / total, 0), 1) * (n - 1); // 0 .. n-1 pages torn
    var w = window.innerWidth, h = window.innerHeight;

    pages.forEach(function (p, i) {
      var t = Math.min(Math.max(f - i, 0), 1);
      if (i === n - 1) t = 0;
      if (t > 0) {
        var dir = i % 2 ? 1 : -1;
        var e = t * t;                       // slow peel, then fling
        var x = dir * (e * w * 0.75 + t * 18);
        var y = -t * 40 - e * h * 0.35;
        var r = dir * (t * 10 + e * 38);
        p.style.transform = 'translate3d(' + x + 'px,' + y + 'px,0) rotate(' + r + 'deg)';
        p.style.opacity = t > 0.92 ? String((1 - t) / 0.08) : '1';
        p.style.visibility = t >= 1 ? 'hidden' : 'visible';
      } else {
        var depth = Math.min(i - f, 3);      // pages waiting underneath sit slightly lower
        p.style.transform = 'translate3d(0,' + (depth * 5) + 'px,0) scale(' + (1 - depth * 0.012) + ')';
        p.style.opacity = '1';
        p.style.visibility = 'visible';
      }
    });

    var k = Math.floor(f), frac = f - k;
    var a = colors[k], b = colors[Math.min(k + 1, n - 1)];
    tear.style.setProperty('--stage', mix(a, b, Math.max(0, (frac - 0.35) / 0.65)));
    setActive(Math.min(n - 1, frac > 0.5 ? k + 1 : k));
  }

  function onScroll() { if (!ticking) { ticking = true; requestAnimationFrame(update); } }
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll);
  update();
})();
