// Address boxes: several addresses each, as chips. Used by To / CC / BCC on the
// queue and by Email / CC on the Customers page.
//
// Enter, a comma, a semicolon or leaving the box turns what was typed into a
// chip; Backspace in an empty box takes the last one off; × removes one. A
// pasted list becomes several chips. Anything that is not an address is left
// in the box, marked, rather than saved. Every change sends the form, which
// saves it without redrawing the boxes being typed in.
(function () {
  var EMAIL = /^[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}$/;

  function box(el) { return el.closest('.tagbox'); }
  function hidden(tb) { return tb.querySelector('input[type=hidden]'); }
  function values(tb) {
    return Array.prototype.map.call(tb.querySelectorAll('.tag-chip'), function (c) { return c.dataset.value; });
  }
  function changed(tb) {
    hidden(tb).value = values(tb).join(', ');
    var input = tb.querySelector('.tag-input');
    if (input) input.placeholder = values(tb).length ? 'add…' : input.dataset.empty || input.placeholder;
    // On the queue the box's form saves itself; elsewhere the box only says it changed.
    var form = tb.closest('form');
    if (form && window.htmx) htmx.trigger(form, 'recips-changed');
    tb.dispatchEvent(new CustomEvent('tags-changed', {bubbles: true}));
  }
  function chip(tb, address) {
    var span = document.createElement('span');
    span.className = 'tag-chip';
    span.dataset.value = address;
    span.textContent = address;
    var x = document.createElement('button');
    x.type = 'button';
    x.className = 'chip-x';
    x.setAttribute('aria-label', 'Remove ' + address);
    x.textContent = '×';
    span.appendChild(x);
    tb.insertBefore(span, tb.querySelector('.tag-input'));
  }
  // Turn what is typed into chips. Returns true if anything was added.
  function commit(input) {
    var tb = box(input);
    var have = values(tb).map(function (v) { return v.toLowerCase(); });
    var bad = [], added = false;
    input.value.split(/[,;\s]+/).forEach(function (a) {
      if (!a) return;
      if (!EMAIL.test(a)) { bad.push(a); return; }
      if (have.indexOf(a.toLowerCase()) < 0) { chip(tb, a); have.push(a.toLowerCase()); added = true; }
    });
    input.value = bad.join(', ');
    input.classList.toggle('is-bad', bad.length > 0);
    input.title = bad.length ? 'Not an email address: ' + bad.join(', ') : '';
    if (added) changed(tb);
    return added;
  }

  document.addEventListener('focusin', function (e) {
    if (e.target.classList && e.target.classList.contains('tag-input') && !e.target.dataset.empty) {
      e.target.dataset.empty = e.target.placeholder;
    }
  });
  document.addEventListener('keydown', function (e) {
    var input = e.target;
    if (!input.classList || !input.classList.contains('tag-input')) return;
    if (e.key === 'Enter' || e.key === ',' || e.key === ';') {
      e.preventDefault();
      commit(input);
    } else if (e.key === 'Backspace' && !input.value) {
      var tb = box(input), chips = tb.querySelectorAll('.tag-chip');
      if (chips.length) { chips[chips.length - 1].remove(); changed(tb); }
    }
  });
  document.addEventListener('focusout', function (e) {
    if (e.target.classList && e.target.classList.contains('tag-input') && e.target.value.trim()) commit(e.target);
  });
  document.addEventListener('paste', function (e) {
    var input = e.target;
    if (!input.classList || !input.classList.contains('tag-input')) return;
    setTimeout(function () { if (/[,;\s]/.test(input.value.trim())) commit(input); }, 0);
  });
  document.addEventListener('click', function (e) {
    var x = e.target.closest && e.target.closest('.chip-x');
    if (!x) return;
    e.stopPropagation();
    var tb = box(x);
    x.parentNode.remove();
    changed(tb);
  });
})();
