// Internal fixed extractor. Workflows supply CSS and declared fields, never page code.
({area, rows, fields, empty, limit, cellLimit, byteLimit, detailLink,
  readyOnly, paging, pageNumber = 1, branch, components, visibleTitles}, checkRows) => {
  const query = components ? composed.query : (root, css) => root.querySelectorAll(css);
  const closest = components ? composed.closest : (node, css) => node.closest(css);
  const contains = components ? composed.contains : (root, node) => root.contains(node);
  const parentOf = components ? composed.parent : node => node.parentElement;
  const visible = components ? composed.visible : el => !closest(el, '[hidden]') &&
    el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  // A display:contents container has no box. Its rows and field elements
  // must still pass their own visibility checks before we read any data.
  const container = el => visible(el) || (!components &&
    getComputedStyle(el).display === 'contents' && !el.closest('[hidden]') &&
    getComputedStyle(el).visibility === 'visible' && getComputedStyle(el).opacity !== '0');
  const failure = (error, row, field) => ({error, row, field});
  try {
    const roots = query(document, area);
    if (roots.length !== 1) return readyOnly ? roots.length > 1 : failure('results_area');
    const root = roots[0];
    if (!container(root)) return readyOnly ? false : failure('hidden_area');
    const foundRows = rows === ':scope' ? [root] : query(root, rows);
    const pending = closest(root, '[aria-busy="true"]') ||
      [...query(root, '[aria-busy="true"]')].some(container) ||
      (!paging && limit > 1 && foundRows.length &&
       Number(foundRows[0].getAttribute('aria-setsize')) > foundRows.length);
    if (pending) return readyOnly ? false : failure('listing_incomplete');
    const markers = [];
    if (empty) for (const marker of query(root, empty)) {
      if (visible(marker)) markers.push(marker);
      if (markers.length > 1) break;
    }
    let navigation;
    if (paging) {
      const scopes = paging.control_scope ? query(document, paging.control_scope) : [document];
      if (scopes.length !== 1 || (paging.control_scope &&
          (!contains(scopes[0], root) || !container(scopes[0]))))
        return readyOnly ? true : failure('ambiguous_paging');
      const scope = scopes[0];
      let next = paging.next_selector ? query(scope, paging.next_selector) : [];
      if (paging.numbered) {
        // Ignore prior and later page numbers. The URL is independently checked in Python.
        next = Array.from(next).filter(link => link.innerText?.trim() === String(pageNumber + 1));
      }
      const end = [];
      const endMarkers = paging.end_selector ? query(scope, paging.end_selector) : [];
      for (const marker of endMarkers) {
        if (visible(marker) && (!paging.mode || marker.checkVisibility({opacityProperty: true})))
          end.push(marker);
        if (end.length > 1) break;
      }
      if (paging.mode) {
        if (end.length > 1 || (end.length && [...next].some(el => visible(el) && !el.disabled)))
          return readyOnly ? true : failure('ambiguous_paging');
        navigation = {end: end.length === 1, truncated: foundRows.length > limit};
        if (!readyOnly && foundRows.length) {
          const items = Array.from(foundRows).slice(0, limit);
          const attr = paging.position_attribute ||
            (items.some(el => el.hasAttribute('aria-posinset')) && 'aria-posinset');
          if (attr) {
            navigation.positions = items.map(el => {
              const raw = el.getAttribute(attr);
              return /^[1-9][0-9]{0,8}$/.test(raw) ? Number(raw) : 0;
            });
          }
          const totals = items.map(el => el.getAttribute('aria-setsize'));
          if (totals.some(value => value !== null && value !== '-1')) {
            if (totals.some(value => value !== totals[0]) || !/^[1-9][0-9]{0,8}$/.test(totals[0]))
              return failure('inconsistent_positions');
            navigation.total = Number(totals[0]);
          }
        }
      } else if (readyOnly) {
        if (!next.length && !end.length) return false;
      } else {
        if (next.length > 1 || end.length > 1 || (next.length && end.length))
          return failure('ambiguous_paging');
        if (end.length === 1) navigation = {end: true};
        else {
          const link = next[0];
          if (!link || link.tagName !== 'A' || !visible(link) ||
              !link.getAttribute('href') || link.hasAttribute('download') ||
              link.getAttribute('aria-disabled') === 'true' || link.hasAttribute('disabled') ||
              (link.target && link.target !== '_self')) return failure('invalid_next_link');
          const target = new URL(link.getAttribute('href'), document.baseURI);
          if (target.href.length > 4096) return failure('next_link_limit');
          navigation = {end: false, url: target.href};
        }
      }
    }
    if (branch && markers.length) return readyOnly ? true : failure('mixed_empty_state');
    if (readyOnly) return branch || foundRows.length > 0 || markers.length > 0;
    if (foundRows.length > limit && !paging?.mode) return failure('row_limit');
    if (checkRows && checkRows(foundRows) !== true) return failure('listing_incomplete');
    if (!foundRows.length)
      return branch || markers.length === 1 ? {records: [], navigation} : failure('unconfirmed_empty');
    if (markers.length) return failure('mixed_empty_state');
    const matches = [];
    for (const row of foundRows) {
      if (matches.length === limit) break;
      matches.push(row);
    }
    const selected = new Set(matches);
    for (const row of matches) {
      for (let parent = parentOf(row); parent && parent !== root; parent = parentOf(parent))
        if (selected.has(parent)) return failure('overlapping_rows');
    }
    let bytes = 0;
    const records = [];
    const hidden = [];
    for (let i = 0; i < matches.length; i++) {
      const row = matches[i];
      if (!container(row)) {
        if (!visibleTitles) return failure('hidden_row', i);
        hidden.push(i);
        continue;
      }
      const record = {};
      for (const [name, spec] of Object.entries(fields)) {
        const cells = spec.selector === ':scope' ? [row] : query(row, spec.selector);
        if (cells.length > 1) return failure('ambiguous_cell', i, name);
        if (!cells.length) {
          if (spec.source === 'class_token') return failure('missing_token', i, name);
          record[name] = null;
          continue;
        }
        const cell = cells[0];
        if (!contains(row, cell) || !visible(cell) ||
            closest(cell, 'input,textarea,select,[contenteditable],iframe'))
          return failure('unsupported_cell', i, name);
        let value;
        if (spec.source === 'class_token') {
          if (closest(cell, 'button, option, [hidden], [aria-hidden="true"]') ||
              !cell.checkVisibility({opacityProperty:true, visibilityProperty:true}))
            return failure('unsupported_cell', i, name);
          const matches = Object.keys(spec.tokens).filter(token => cell.classList.contains(token));
          if (matches.length !== 1)
            return failure(matches.length ? 'contradictory_tokens' : 'missing_token', i, name);
          value = String(spec.tokens[matches[0]]);
        } else if (spec.source === 'text') {
          value = components ? composed.text(cell) : cell.innerText;
        } else {
          value = cell.getAttribute(spec.source);
        }
        if (value === null || value === undefined || value === '') { record[name] = null; continue; }
        if (value.length > cellLimit * 2 || [...value].length > cellLimit) return failure('cell_limit', i, name);
        if (spec.text_before !== null && spec.text_before !== undefined) {
          const parts = value.split(spec.text_before);
          if (parts.length !== 2) return failure('text_separator', i, name);
          value = parts[0];
        }
        if (spec.source !== 'href' && spec.normalize_whitespace) value = value.replace(/\s+/g, ' ').trim();
        if (spec.source === 'href') {
          if (name === detailLink && (cell.tagName !== 'A' || /[?#]/.test(value) ||
              closest(cell, 'form,[inert],[aria-hidden="true"],[aria-disabled="true"]') ||
              cell.matches('[download],[disabled],[form],[formaction]')))
            return failure('invalid_detail_link', i, name);
          const url = new URL(value, document.baseURI);
          if (spec.heading_link) {
            // An anchor identifies its own heading. It never authorizes a visit.
            const id = row.id;
            const target = document.URL + '#' + id;
            if (!/^H[1-6]$/.test(row.tagName) || cell.tagName !== 'A' ||
                !/^[\p{L}\p{N}_.-]+$/u.test(id) ||
                (value !== '#' + id && value !== target) ||
                url.href !== new URL(target).href ||
                document.querySelectorAll('#' + CSS.escape(id)).length !== 1)
              return failure('invalid_heading_link', i, name);
          } else {
            url.hash = '';
          }
          value = url.href;
        }
        bytes += new TextEncoder().encode(value).length;
        if (bytes > byteLimit) return failure('byte_limit');
        record[name] = value;
      }
      records.push(record);
    }
    return visibleTitles ? {records, navigation, hidden} : {records, navigation};
  } catch (error) {
    const known = ['component_unavailable', 'component_ambiguous', 'component_limit'];
    return readyOnly ? true : failure(known.includes(error.message) ? error.message : 'invalid_selector_or_link');
  }
}
