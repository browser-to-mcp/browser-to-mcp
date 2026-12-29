// Fixed application code. Never execute code supplied by a page or model.
(input, track) => {
  const inventory = input === true;
  const verify = input && typeof input === 'object';
  const excluded = 'script,style,noscript,template,input,textarea,select,option,[contenteditable],iframe,[hidden],svg,canvas';
  let has_password = !!document.querySelector('input[type="password"]');
  const tooLarge = {nodes: [], clipped: true, has_password};
  const tree = [];
  const stack = [];
  let pendingHost = false;
  const evidence = {
    frames: 0, open_roots: 0, busy: false, pending: false, populated: false, incomplete: false,
    empty_marker: false, scrollable: false, next_link: false
  };

  // Walk iteratively. One deeply nested branch must not end the entire scan.
  // Budget inspected elements separately from the much smaller model input.
  function enter(element, parent, nth) {
    if (track && element.localName === 'iframe') evidence.frames++;
    if (element.matches('input[type="password"]')) has_password = true;
    if (element.matches(excluded)) return;
    const style = getComputedStyle(element);
    if (style.visibility !== 'visible' || style.opacity === '0' ||
        (style.display !== 'contents' && !element.checkVisibility())) return;
    const depth = (parent?.depth || 0) + Number(!!element.shadowRoot);
    // Keep just the host/slot chain, including when an assigned light node moves.
    let owners = parent?.owners;
    if (parent && (parent.element.shadowRoot || composed.slot(parent.element)))
      owners = [...(owners || []), parent.element];
    const item = {
      element, parent, owners, nth, tag: element.localName, depth, cursor: 0,
      nodes: composed.children(element, depth),
      counts: new Map(), children: [], link: element.matches('a[href]'),
      article: element.localName === 'article',
      peripheral: parent?.peripheral || element.matches('header,footer,aside,nav'),
    };
    if (track && !item.peripheral) {
      if (element.shadowRoot) evidence.open_roots++;
      if (element.localName.includes('-') && !element.shadowRoot && !element.matches(':defined')) {
        if (!item.nodes.length) pendingHost = true;
        // Slot assignments can move and reorder already-visible light children.
        if (element.querySelector(':scope > [slot]')) evidence.busy = true;
      }
      if (parent && element.hasAttribute('aria-setsize'))
        parent.expected = Math.max(parent.expected || 0, Number(element.getAttribute('aria-setsize')) || 0);
      if (element.matches('a[rel~="next"][href]')) evidence.next_link = true;
      if (element.matches('[aria-busy="true"]')) evidence.busy = true;
      if (element.matches('.empty,.no-results,[data-empty="true"]')) evidence.empty_marker = true;
      if ((/^(auto|scroll|overlay)$/.test(style.overflowY) || element === document.body)
          && element.scrollHeight > (element === document.body ? innerHeight : element.clientHeight))
        evidence.scrollable = true;
      if (element.matches('[role="list"],[role="grid"],[role="feed"],ul,ol,tbody') ||
          /(^|[\s_-])(list|listings|results)([\s_-]|$)/i.test(element.id + ' ' + element.className))
        item.list = true;
    }
    if (parent) parent.children.push(item);
    stack.push(item);
    tree.push(item);
  }
  try {
    if (document.body) enter(document.body, null, 1);
    while (stack.length) {
      const item = stack[stack.length - 1];
      const child = item.nodes[item.cursor++];
      if (!child) {
        stack.pop();
        item.end = tree.length;
        if (item.expected > item.children.length) evidence.incomplete = true;
        if (item.list) {
          if (!item.children.length && !Array.prototype.some.call(item.nodes,
              child => child.nodeType === Node.TEXT_NODE && child.textContent.trim())) evidence.pending = true;
          if (item.children.length >= 2) evidence.populated = true;
        }
        if (item.parent) {
          item.parent.link ||= item.link;
          item.parent.article ||= item.article;
        }
        continue;
      }
      composed.charge();
      if (child.nodeType !== Node.ELEMENT_NODE) continue;
      const nth = (item.counts.get(child.localName) || 0) + 1;
      item.counts.set(child.localName, nth);
      enter(child, item, nth);
    }
  } catch (error) {
    if (error.message === 'component_limit') return verify ? false : tooLarge;
    throw error;
  }
  if (pendingHost && !evidence.populated && !evidence.empty_marker)
    evidence.pending = true;

  function describe(item, id) {
    const {element, parent, nth, tag} = item;
    let text = '';
    for (const child of item.nodes) {
      if (child.nodeType === Node.TEXT_NODE) text += ' ' + child.textContent.slice(0, 512);
      if (text.length > 512) break;
    }
    const attrs = {};
    for (const key of ['id', 'class', 'role', 'title', 'href', 'aria-label', 'slot']) {
      const value = element.getAttribute(key);
      if (inventory && key === 'href' && (value?.length > 512 ||
          element.matches('[download],[disabled],[aria-disabled="true"],[target]:not([target="_self"])'))) continue;
      if (value) attrs[key] = value.slice(0, 512).toWellFormed();
    }
    if (composed.slot(element) && element.name) attrs.name = element.name.slice(0, 128);
    const hints = {};
    if (item.list) hints.listing_area = true;
    if (tag !== 'body' && /^(auto|scroll|overlay)$/.test(getComputedStyle(element).overflowY) &&
        element.scrollHeight > element.clientHeight) hints.inner_scroll = true;
    if (element.matches('[class*="pagin" i]')) hints.pagination_group = true;
    if (tag === 'a' || tag === 'button') {
      if (element.form || composed.closest(element, 'form,[inert],[contenteditable],[aria-hidden=true],[aria-disabled=true]') ||
          element.matches(':disabled,[disabled],[form],[formaction],[download],[popovertarget],[commandfor]'))
        hints.unsafe_control = true;
      else if (element.matches('[target]:not([target="_self"])')) {
        hints.unsafe_control = true;
        // A direct document read never clicks the link or opens its target.
        if (element.matches('a[href][target="_blank" i]')) hints.link_only = true;
      }
      else if (tag === 'button' && element.type === 'button') hints.load_button = true;
      else if (element.matches('a[rel~="next"]')) hints.next_link = true;
    }
    return {id, ...hints, ...(element.shadowRoot ? {open_root: true} : {}), parent: parent ? parent.id : null, nth, tag,
      text: text.replace(/\s+/g, ' ').trim().slice(0, 512).toWellFormed(), attrs};
  }

  // A section can contain hundreds of linked rows and a trailing "more" link.
  // A card needs a link of its own. After a plain section heading, ignore
  // explanatory text and stop at the list so its footer cannot supply the link.
  function hasCardLink(item) {
    let headed = false;
    for (const child of item.children) {
      if (child.group || child.containsGroup) {
        if (headed) break;
        continue;
      }
      if (child.link && (!headed || child.tag === 'a')) return true;
      if (child.element.matches('h1,h2,h3,h4,h5,h6,[role="heading"]')) headed = true;
    }
    return false;
  }

  // A group is made of sibling cards, never a slice of the final output.
  // Keep category links intact on inventory home pages.
  function groupCards() {
    for (let i = tree.length - 1; i >= 0; i--) {
      const parent = tree[i];
      parent.containsGroup = parent.children.some(child => child.containsGroup);
      if (parent.children.length <= 3) continue;
      const groups = new Map();
      for (const item of parent.children) {
        if (inventory && !item.article && parent.tag !== 'ol') continue;
        if (item.element.matches('a[rel~="next"],a[rel~="prev"]')) continue;
        if (!groups.has(item.tag)) groups.set(item.tag, []);
        groups.get(item.tag).push(item);
      }
      for (const [tag, siblings] of groups) {
        let members = siblings.filter(m => inventory ||
          m.article || tag === 'tr' || m.link || m.children.length >= 2);
        if (members.length <= 3) continue;
        // Sibling page sections often contain unrelated lists. A common tag
        // alone cannot identify a card unless it is itself a row or link.
        if (!['article', 'li', 'tr', 'a'].includes(tag)) {
          // A grid may itself contain repeated size or color options on each card.
          // Only sample the outer grid when the cards have their own links.
          if (members.some(m => m.containsGroup)) {
            if (!members.every(m => m.containsGroup && m.link)) continue;
            if (!members.some(hasCardLink)) continue;
          }
          const [first] = members;
          const classes = Array.from(first.element.classList).slice(0, 12);
          if (classes.length) {
            const shared = classes.find(c => members.every(m => m.element.classList.contains(c)));
            if (!shared) continue;
            // Include damaged cards with the same class, but not unrelated
            // spacers or placeholder divs between cards.
            members = siblings.filter(m => m.element.classList.contains(shared));
          } else if (!members.every(m => m.children[0]?.tag === first.children[0]?.tag)) {
            continue;
          }
        } else if (tag === 'li') {
          members = siblings;
        }
        parent.containsGroup = true;
        for (const [index, item] of members.entries()) {
          item.group = members;
          item.index = index;
        }
      }
    }
  }

  // If menus and other surrounding content still fill the budget, retain
  // card examples, their real ancestry and navigation controls. Never return
  // a prefix of a card, or a focused view with no verifiable row group.
  function focusListings() {
    for (let i = tree.length - 1; i >= 0; i--) {
      const item = tree[i];
      item.example = item.group && !item.peripheral;
      item.control = item.element.matches(
        'a[rel~="next"],[aria-current="page"],button,[class*="pagin" i],[class~="next" i],' +
        '[class~="end" i],[class*="load-more" i],[class*="no-results" i]');
      item.keep = item.example || item.control || item.children.some(child => child.keep);
    }
  }

  const encoder = new TextEncoder();
  // Reserve space for the bounded signals, counters and resource type lists.
  // Use the same budget when preview checks membership of sampled cards.
  const nodeBudget = 65536 - 768;
  function render(examples, focused = false) {
    const nodes = [], sampled_groups = [], groups = [];
    let bytes = 128, keepUntil = 0;
    for (let i = 0; i < tree.length;) {
      const item = tree[i++];
      if (focused && i > keepUntil && !item.keep) {
        i = item.end;
        continue;
      }
      if (item.group && item.index >= examples) {
        i = item.end;
        continue;
      }
      if (focused && (item.example || item.control)) keepUntil = Math.max(keepUntil, item.end);
      if (nodes.length >= 600) return null;
      item.id = nodes.length;
      const node = describe(item, item.id);
      if (track) track(item.element, item.id, item.owners);
      // Allow for the spaces in the worker's JSON serialization.
      const attrCount = Object.keys(node.attrs).length;
      bytes += encoder.encode(JSON.stringify(node)).length + 13 + Math.max(0, attrCount * 2 - 1);
      if (item.group && item.index === 0) {
        groups.push(item.group);
        sampled_groups.push({parent: node.parent, tag: item.tag, count: item.group.length, shown: examples});
        bytes += 96;
      }
      if (bytes > nodeBudget) return null;
      nodes.push(node);
    }
    if (focused && !groups.length) return null;
    if (verify) {
      // The proposal may arrive in another worker, on a newly loaded document.
      // Check actual DOM membership, never trust counts supplied by the model.
      const selected = new Set();
      for (const row of input.rows) {
        for (let p = row; p && !selected.has(p); p = composed.parent(p)) selected.add(p);
      }
      let covered = false;
      for (const [index, group] of groups.entries()) {
        const matches = group.filter(({element}) => selected.has(element));
        if (!matches.length) continue;
        if (matches.length !== group.length) return false;
        const {parent, tag, count} = sampled_groups[index];
        if (!input.groups.some(g => g.parent === parent && g.tag === tag && g.count === count))
          return false;
        covered = true;
      }
      return covered;
    }
    const result = {nodes, clipped: false, has_password};
    if (track) result.evidence = evidence;
    if (sampled_groups.length) result.sampled_groups = sampled_groups;
    if (focused) result.focused = true;
    return result;
  }

  if (!inventory && !verify && tree.length <= 600) {
    const complete = render(0);
    if (complete) return complete;
  }
  groupCards();
  for (const examples of [3, 1]) {
    const result = render(examples);
    if (result !== null) return result;
  }
  if (!inventory) {
    focusListings();
    for (const examples of [3, 1]) {
      const result = render(examples, true);
      if (result !== null) return result;
    }
  }
  return tooLarge;
}
