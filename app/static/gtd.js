// GTD 검토 탭 화면: 후보·6블록 제안 카드, 한 건씩 Claude 상담과 처리 단추, 되돌리기, 주별 통계 그래프, 처리 내역
(function () {
    'use strict';
    const $ = (s, el) => (el || document).querySelector(s);
    const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
        { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const KINDS = ['complete', 'next_action', 'set_when', 'someday', 'move', 'trash', 'suggest'];
    const KIND_LABEL = { complete: '완료', next_action: '다음 행동', add_next: '다음 행동 추가', set_when: '날짜 지정',
        someday: 'Someday', move: '이동', trash: '삭제', skip: '넘김',
        suggest: '제안 처리', accept: 'Things에 넣기', reject: '안 함' };
    const KIND_COLOR = { complete: 'var(--s1)', next_action: 'var(--s2)', add_next: 'var(--s2)', set_when: 'var(--s3)',
        someday: 'var(--s4)', move: 'var(--s5)', trash: 'var(--s6)', skip: 'var(--border-strong)',
        suggest: 'var(--s7)', accept: 'var(--s7)', reject: 'var(--s7)' };
    const GROUPS = ['daily', 'suggest', 'inbox', 'projects', 'recurring'];
    const isSug = (x) => !!x && /^sg\d+$/.test(x.id || '');
    const urlGroup = new URLSearchParams(location.search).get('g');
    const S = { data: null, group: GROUPS.includes(urlGroup) ? urlGroup : 'daily', cur: null, item: null, pa: null, busy: false,
        hist: { q: '', kind: 'all', offset: 0 }, lastAction: null };

    async function api(url, opt) {
        let r;
        try {
            r = await fetch(url, Object.assign({ cache: 'no-store' }, opt || {}));
        } catch (e) {
            return { ok: false, error: '서버에 닿지 않습니다. 연결을 확인해 주세요.' };
        }
        let d = null;
        try { d = await r.json(); } catch (e) { /* 아래에서 처리 */ }
        if (!d) return { ok: false, error: `서버 오류(${r.status})`, status: r.status };
        if (!d.ok) d.status = r.status;
        return d;
    }
    const postJSON = (url, body) => api(url, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

    function toast(msg) {
        const t = $('#toast');
        if (!t) return;
        t.textContent = msg;
        t.classList.add('is-show', 'show');
        clearTimeout(toast._t);
        toast._t = setTimeout(() => t.classList.remove('is-show', 'show'), 2600);
    }

    // ---------------- 후보 목록 ----------------
    // 서버가 마지막으로 읽어 둔 후보를 바로 그리고, 10분이 지났으면 뒤에서 Things 를 새로 읽어 바꿔 그린다
    const STALE_SEC = 600;
    async function loadCandidates(force) {
        const box = $('#gtd-cards');
        if (!S.data) box.innerHTML = '<p class="gtd-empty">Things 에서 후보를 읽는 중…</p>';
        $('#gtd-reload').disabled = true;
        if (force) $('#gtd-foot').textContent = 'Things 에서 새로 읽는 중…';
        const d = await api('/gtd/api/candidates' + (force ? '?force=1' : ''));
        $('#gtd-reload').disabled = false;
        if (!d.ok) {
            if (S.data) { toast(d.error); return; }
            box.innerHTML = `<p class="gtd-msg is-err">${esc(d.error)}</p>`;
            return;
        }
        applyCandidates(d);
        if (!force && d.age > STALE_SEC) loadCandidates(true);
    }

    function applyCandidates(d) {
        S.data = d;
        d.done_list = d.done_list || [];
        updateCounts();
        $('[data-k="inbox"]', $('#gtd-tiles')).textContent = d.counts.inbox;
        if (!d.daily.length && S.group === 'daily' && !renderCards._touched) S.group = 'inbox';
        if (urlGroup && !renderCards._touched) renderCards._touched = true;
        // 수시 목록을 고치는 중이면 그 칸을 덮지 않는다(닫을 때 다시 그린다)
        if (!S.editing) renderCards();
        const ago = d.age < 60 ? '방금' : d.age < 3600 ? `${Math.round(d.age / 60)}분 전` : `${Math.round(d.age / 3600)}시간 전`;
        $('#gtd-foot').textContent = `${d.at} 기준(${ago}) · ↻ 후보로 새로 읽기 · 오늘 처리 ${d.done_today}건`;
    }

    function listOf(g) {
        if (!S.data) return [];
        return S.data[g] || [];
    }

    // 오늘 처리한 것(되돌리지 않은 기록). 목록에서는 빼고 그 묶음 맨 아래에 흐리게 다시 보인다.
    // 프로젝트에 할 일을 더한 기록(add_next)은 프로젝트 자체를 처리한 것이 아니라 그 프로젝트 안에만 보인다.
    function doneIds() {
        return new Set((S.data ? S.data.done_list : []).filter((r) => r.action !== 'add_next' && r.action !== 'place').map((r) => r.things_id));
    }
    function openOf(g) {
        const ids = doneIds();
        return listOf(g).filter((x) => !ids.has(x.id));
    }
    function doneOf(g) {
        return S.data ? S.data.done_list.filter((r) => r.grp === g) : [];
    }

    // 묶음 머리 숫자 = 남은 수(회차는 남은/오늘 전체), 메뉴 배지 = 회차 남은 수
    function updateCounts() {
        GROUPS.forEach((g) => {
            const b = $(`[data-c="${g}"]`);
            if (!b) return;
            const n = openOf(g).length;
            b.textContent = g === 'daily' ? (n + doneOf('daily').length ? `${n}/${n + doneOf('daily').length}` : '0') : n;
        });
        updateBadge();
    }

    function doneCardHTML(r) {
        const src = r.source === 'chat' ? ' · 대화' : r.source === 'chat-tab' ? ' · 상담창 대화' : '';
        return `<div class="gtd-donec${r.id === S.justDone ? ' is-new' : ''}">
            <span class="gtd-donek" aria-hidden="true">✓</span>
            <div class="gtd-doneb"><div class="gtd-ct">${esc(r.title || '(제목 없음)')}</div>
            <div class="gtd-cm"><span class="gtd-pill">${esc(r.kind)}</span><span>${esc((r.ts || '').slice(11, 16))}${src}</span>${r.detail ? `<span>${esc(r.detail)}</span>` : ''}</div></div>
            ${r.action === 'accept' && r.new_id && r.undoable ? `<button type="button" class="gtd-doneu" data-placenew="${esc(r.new_id)}" data-title="${esc(r.title)}">칸에 넣기</button>` : ''}
            ${r.undoable ? `<button type="button" class="gtd-doneu" data-undo="${r.id}">${r.action === 'place' ? '칸 비우기' : '되돌리기'}</button>` : ''}
        </div>`;
    }
    function doneBlock(rows) {
        return rows.length ? `<div class="gtd-donehead">오늘 처리 ${rows.length}</div>` + rows.map(doneCardHTML).join('') : '';
    }

    // 확인용(확인만 하면 되는 일) 여부: 매킷이 칩에서 고른 값이 먼저, 없으면 엔진이 '확실'하다고 본 것만
    function chkOf(x) {
        const v = (S.chk || {})[x.id];
        return v !== undefined ? v : x.check_only === 'yes';
    }
    function chkChipHTML(x) {
        const v = (S.chk || {})[x.id];
        if (x.check_only === 'maybe' && v === undefined) {
            return `<div class="gtd-chk-q">확인만 하면 되는 일일까요?
                <button type="button" data-chk="1" data-id="${esc(x.id)}">예</button>
                <button type="button" data-chk="0" data-id="${esc(x.id)}">아니요</button></div>`;
        }
        return '';
    }

    function sugCardHTML(x) {
        const when = x.when_hint ? `<span class="gtd-pill">언제쯤 ${esc(x.when_hint)}</span>` : '';
        return `<div class="gtd-sugw" data-oid="${esc(x.id)}">
            <button type="button" class="gtd-cardi" data-id="${esc(x.id)}"
            aria-current="${S.cur && S.cur.id === x.id ? 'true' : 'false'}">
            <div class="gtd-ct">${esc(x.title)}</div>
            <div class="gtd-cm"><span>${esc(x.where)}</span>${when}<span class="gtd-pill">${x.age ? x.age + '일 전 제안' : '오늘 제안'}</span>${chkOf(x) ? `<span class="gtd-pill is-chk" title="Things 에 '확인용' 태그로 넣습니다">확인용</span>` : ''}</div>
            ${x.notes ? `<div class="gtd-cn">${esc(x.notes)}</div>` : ''}
            </button>
            <div class="gtd-sug-acts">
                <button type="button" data-sa="accept" data-id="${esc(x.id)}" aria-label="Things에 넣기: ${esc(x.title)}" title="Things에 넣기">
                    <svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true"><circle cx="12" cy="12" r="12" fill="var(--things-blue)"/><path d="M12 7v10M7 12h10" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/></svg></button>
                <button type="button" data-sa="reject" data-id="${esc(x.id)}" aria-label="안 함: ${esc(x.title)}" title="안 함">
                    <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><circle cx="12" cy="12" r="11" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M8.6 8.6l6.8 6.8M15.4 8.6l-6.8 6.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg></button></div>
            ${chkChipHTML(x)}
        </div>`;
    }

    function recCardHTML(x) {
        if (S.editing === x.id) return recFormHTML(x);
        return `<div class="gtd-rec" data-rid="${esc(x.id)}" data-oid="${esc(x.id)}">
            <div class="gtd-rec-b"><div class="gtd-rec-t">${esc(x.title || '(제목 없음)')}</div>
            ${x.notes ? `<div class="gtd-rec-n">${esc(x.notes)}</div>` : ''}</div>
            <button type="button" class="gtd-rec-e" data-re="edit" data-id="${esc(x.id)}" aria-label="고치기: ${esc(x.title)}" title="고치기">
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M11.3 2.3a1.4 1.4 0 0 1 2 2L5.6 12 2.5 13.5 4 10.4z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg></button>
        </div>`;
    }

    // 수시 편집 칸(추가는 id 가 'new'). 메모는 고칠 때 Things 에서 전문을 읽어 채운다
    function recFormHTML(x) {
        return `<form class="gtd-recf" data-rid="${esc(x.id)}">
            <label><span>제목</span><input name="title" maxlength="200" required value="${esc(x.title || '')}"></label>
            <label><span>메모(선택)</span><textarea name="notes" rows="3" maxlength="2000">${esc(x.full_notes != null ? x.full_notes : '')}</textarea></label>
            ${x.id === 'new' ? '<label class="gtd-chk"><input type="checkbox" name="chk"> 확인용(확인만 하면 되는 일)</label>' : ''}
            <div class="gtd-recf-a"><button type="submit" class="is-primary">${x.id === 'new' ? '추가' : '저장'}</button>
            <button type="button" data-re="cancel">취소</button>
            ${x.id === 'new' ? '' : `<button type="button" class="is-del" data-re="trash" data-id="${esc(x.id)}">삭제</button>`}</div>
        </form>`;
    }

    // 다른 프로젝트로 넘긴 할 일(→태그): '→일상 진행 중 · N일째', 3일이면 맨 위(서버가 올림), 7일이면 물어볼 것
    function handTxt(h) {
        return `→${h.to.join('·')} 진행 중` + (h.age == null ? '' : ` · ${h.age}일째`);
    }
    function handSumHTML() {
        const h = S.data && S.data.handoff;
        if (!h) return '';
        return `<p class="gtd-sdhead gtd-handsum">${h.n ? `넘겨 둔 건 ${h.n}건` + (h.oldest != null ? `, 가장 오래된 것 ${h.oldest}일째` : '') : '넘겨 둔 건 없음'}</p>`;
    }
    function cardHTML(x) {
        if (isSug(x)) return sugCardHTML(x);
        if (x.rule === 'recurring') return recCardHTML(x);
        const old = x.age >= 30 ? ' is-old' : '';
        return `<button type="button" class="gtd-cardi" data-id="${esc(x.id)}" data-oid="${esc(x.id)}"
            aria-current="${S.cur && S.cur.id === x.id ? 'true' : 'false'}">
            <div class="gtd-ct">${esc(x.title || '(제목 없음)')}</div>
            <div class="gtd-cm"><span>${esc(x.where)}</span>${x.rule === 'project'
                ? `<span class="gtd-pill${x.open_n ? '' : ' is-old'}">${x.open_n ? '남은 할 일 ' + x.open_n : '다음 행동 없음'}</span>`
                : x.handoff ? `<span class="gtd-pill is-hand${x.handoff.up ? ' is-old' : ''}">${esc(handTxt(x.handoff))}</span>${x.handoff.ask ? '<span class="gtd-pill is-old">물어볼 것</span>' : ''}`
                    : `<span class="gtd-pill${old}">${x.age}일째</span>`}${x.rule_label && S.group === 'daily' ? `<span>${esc(x.rule_label)}</span>` : ''}${x.pick ? '<span class="gtd-pill is-pick">오늘의 2건</span>' : ''}</div>
            ${x.notes ? `<div class="gtd-cn">${esc(x.notes)}</div>` : ''}
        </button>`;
    }

    function renderCards() {
        $$('.gtd-seg [role="tab"]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.g === S.group)));
        const items = openOf(S.group);
        items.forEach((x) => { x._g = S.group; });
        const done = doneOf(S.group);
        const box = $('#gtd-cards');
        const hs = S.group === 'daily' ? handSumHTML() : '';
        if (!items.length && !done.length && S.group !== 'recurring' && S.group !== 'daily') {
            const msg = { daily: '오늘 회차 항목과 Things Today 가 비었습니다(도서 반납은 뺍니다).',
                inbox: 'Inbox 가 비었습니다.', projects: '진행 중인 프로젝트가 없습니다.', recurring: "Things '🔁 수시' 프로젝트에 할 일이 없습니다.",
                suggest: '새 제안이 없습니다(매일 05:30 에 기록을 보고 만듭니다).' }[S.group];
            box.innerHTML = `<p class="gtd-empty">${msg}</p>`;
            return;
        }
        const head = S.group === 'recurring'
            ? `<div class="gtd-rechead"><p class="gtd-sdhead">시간 날 때 수시로 할 작업 · 고치면 Things '🔁 수시'에 바로 반영</p>
               <button type="button" class="gtd-rec-e is-add" data-re="add" aria-label="수시 할 일 추가" title="추가">+</button></div>
               ${S.editing === 'new' ? recFormHTML({ id: 'new', title: '', full_notes: '' }) : ''}` : '';
        // 제안 묶음: 새 제안 아래에 'Inbox에서 오늘의 2건'(기존 할 일이라 열어서 상담·처리)
        let list = items.map(cardHTML).join('');
        if (S.group === 'suggest') {
            const sg = items.filter(isSug), pk = items.filter((x) => !isSug(x));
            list = (sg.length ? sg.map(cardHTML).join('') : '<p class="gtd-empty">새 제안이 없습니다.</p>')
                + (pk.length ? `<p class="gtd-sdhead">Inbox에서 오늘의 2건</p>` + pk.map(cardHTML).join('') : '');
        }
        box.innerHTML = hs + head + (items.length ? list : `<p class="gtd-empty">${S.group === 'recurring' ? "'🔁 수시' 에 할 일이 없습니다." : '남은 것이 없습니다.'}</p>`) + doneBlock(done);
        S.justDone = null;
    }

    // ---------------- 수시 목록 편집(Things '🔁 수시' 에 바로 반영) ----------------
    async function recEdit(op, id, btn) {
        if (op === 'add') { S.editing = 'new'; renderCards(); $('.gtd-recf input').focus(); return; }
        if (op === 'cancel') { S.editing = null; renderCards(); return; }
        const x = listOf('recurring').find((y) => y.id === id);
        if (!x) return;
        if (op === 'trash') {
            if (!confirm(`'${x.title}' 을 Things 휴지통으로 보낼까요?`)) return;
            btn.disabled = true;
            const d = await postJSON('/gtd/api/recurring', { op: 'trash', id });
            if (!d.ok) { btn.disabled = false; toast(d.error); return; }
            S.data.recurring = listOf('recurring').filter((y) => y.id !== id);
            S.editing = null;
            toast(`삭제했습니다(Things 휴지통): ${x.title}`);
            updateCounts(); renderCards();
            return;
        }
        if (op === 'edit') {
            btn.disabled = true;
            const d = await api('/gtd/api/item/' + encodeURIComponent(id));
            btn.disabled = false;
            if (!d.ok || !d.item) { toast(d.error || 'Things 에서 이 할 일을 찾지 못했습니다.'); return; }
            x.full_notes = d.item.notes || '';
            S.editing = id;
            renderCards();
            $('.gtd-recf input').focus();
        }
    }

    async function recSave(form) {
        const id = form.dataset.rid, b = $('button[type="submit"]', form);
        const title = form.title.value.trim(), notes = form.notes.value.trim();
        if (!title) { form.title.focus(); return; }
        b.disabled = true;
        const d = await postJSON('/gtd/api/recurring', id === 'new'
            ? { op: 'add', title, notes, check_only: !!(form.chk && form.chk.checked) } : { op: 'edit', id, title, notes });
        b.disabled = false;
        if (!d.ok) { toast(d.error); return; }
        const list = listOf('recurring');
        if (id === 'new') list.push(d.item);
        else { const i = list.findIndex((y) => y.id === id); if (i >= 0) list[i] = d.item; }
        S.data.recurring = list;
        S.editing = null;
        toast(id === 'new' ? `추가했습니다: ${title}` : `고쳤습니다: ${title}`);
        updateCounts(); renderCards();
    }

    function findCard(id) {
        for (const g of [S.group, ...GROUPS]) {
            const x = listOf(g).find((y) => y.id === id);
            if (x) return x;
        }
        return null;
    }

    // ---------------- 상담 패널 ----------------
    function showPanel(on) {
        $('#gtd-panel').hidden = !on;
        $('#gtd-panel-empty').hidden = on;
        document.body.classList.toggle('gtd-sheet', on && matchMedia('(max-width: 720px)').matches);
    }

    async function openItem(card) {
        S.cur = card;
        S.item = null;
        $$('.gtd-cardi').forEach((b) => b.setAttribute('aria-current', String(b.dataset.id === card.id)));
        showPanel(true);
        closeQ();
        const sug = isSug(card);
        $('#gtd-quick').hidden = sug;
        $('#gtd-squick').hidden = !sug;
        $('#gtd-open').hidden = sug;
        $('#gtd-ph-title').textContent = card.title;
        $('#gtd-ph-meta').innerHTML = `<span>${esc(card.where)}</span><span class="gtd-pill">${card.handoff ? esc(handTxt(card.handoff)) : card.age + '일째'}</span>` +
            (card.rule_label ? `<span>${esc(card.rule_label)}</span>` : '');
        $('#gtd-open').href = 'things:///show?id=' + encodeURIComponent(card.id);
        $('#gtd-notes').hidden = true;
        $('#gtd-reason').hidden = true;
        handBox(card);
        $('#gtd-ptodos').hidden = true;
        $('#gtd-parent').hidden = !card.parent;
        if (card.parent) $('#gtd-parent').textContent = '← ' + card.parent.title;
        $('#gtd-recs').innerHTML = '';
        $$('#gtd-quick button').forEach((b) => { b.disabled = false; });
        $('#gtd-thread').innerHTML = '<div class="gtd-think"><span class="gtd-dots"><i></i><i></i><i></i></span>Things 에서 읽는 중…</div>';
        const d = await api('/gtd/api/item/' + encodeURIComponent(card.id));
        if (S.cur !== card) return;
        if (!d.ok) { renderThread([], d.error); return; }
        if (!d.item) {
            renderThread([], 'Things 에서 이 할 일을 찾지 못했습니다. 이미 처리됐을 수 있습니다. ↻ 후보로 목록을 새로 읽어 주세요.');
            return;
        }
        S.item = d.item;
        S.pa = d.places || S.pa;
        loadPlace('', false);
        const it = d.item;
        $('#gtd-ph-title').textContent = it.name;
        const meta = [];
        if (it.kind === 'suggest') {
            meta.push(`<span>${esc(it.source || '제안')}</span>`, `<span class="gtd-pill">${esc(it.made_date)} 제안</span>`);
            if (it.when_hint) meta.push(`<span class="gtd-pill">언제쯤 ${esc(it.when_hint)}</span>`);
            if (it.status !== 'new') meta.push(`<span class="gtd-pill">${it.status === 'accepted' ? '넣음' : '안 함'}</span>`);
            $('#gtd-ph-meta').innerHTML = meta.join('');
            // 근거는 제목 바로 아래 강조 칸에 줄바꿈 그대로(무슨 내용인지 바로 보이게)
            if (it.notes && it.notes.trim()) {
                $('#gtd-reason').hidden = false;
                $('#gtd-reason-body').textContent = it.notes;
            }
            renderThread(d.chat, null, d.actions);
            return;
        }
        meta.push(`<span>${esc(it.project ? '프로젝트: ' + it.project : (it.list || '') + (it.area ? ' · ' + it.area : ''))}</span>`);
        if (it.kind === 'project') meta.push('<span class="gtd-pill">프로젝트</span>');
        if (it.tags) meta.push(`<span class="gtd-pill">${esc(it.tags)}</span>`);
        meta.push(card.handoff ? `<span class="gtd-pill is-hand${card.handoff.up ? ' is-old' : ''}">${esc(handTxt(card.handoff))}</span>`   // 넘긴 건은 넘긴 날부터 센다
            : `<span class="gtd-pill${card.age >= 30 ? ' is-old' : ''}">${card.age}일째</span>`);
        const closed = it.status !== 'open' || it.list === 'Trash';
        if (closed) meta.push(`<span class="gtd-pill">${it.list === 'Trash' ? '삭제됨' : '이미 완료'}</span>`);
        $$('#gtd-quick button').forEach((b) => { b.disabled = closed; });
        $('#gtd-ph-meta').innerHTML = meta.join('');
        if (it.notes && it.notes.trim()) {
            $('#gtd-notes').hidden = false;
            $('#gtd-notes-body').textContent = it.notes;
        }
        if (it.kind === 'project') renderProjTodos(card, it.open_todos || []);
        $('[data-q="next_action"]').textContent = it.kind === 'project' ? '할 일 추가…' : '다음 행동…';
        renderThread(d.chat, null, d.actions);
    }

    // 프로젝트 상담: 남은 할 일을 보여 주고, 누르면 그 할 일을 따로 열어 처리한다(돌아오면 프로젝트로)
    function renderProjTodos(card, all) {
        const box = $('#gtd-ptodos');
        const ids = doneIds();
        const todos = all.filter((t) => !ids.has(t.id));
        box.hidden = false;
        box.innerHTML = `<div class="gtd-pt-h">남은 할 일 ${todos.length}건${todos.length ? ' · 눌러서 하나씩 처리' : ' · 아래 \'할 일 추가…\' 로 다음 행동을 넣으세요'}</div>` +
            todos.map((t) => `<button type="button" class="gtd-pt" data-tid="${esc(t.id)}">${esc(t.name)}</button>`).join('') +
            doneBlock(doneOf('projects/' + card.id));
        S.justDone = null;
        box.onclick = (e) => {
            const u = e.target.closest('[data-undo]');
            if (u) { undo(+u.dataset.undo); return; }
            const b = e.target.closest('[data-tid]');
            if (!b) return;
            const t = todos.find((x) => x.id === b.dataset.tid);
            if (t) openItem({ id: t.id, title: t.name, where: '프로젝트:' + card.title, rule: 'project', age: 0, parent: card });
        };
    }

    // 넘긴 할 일을 열면 묻는 칸: 계속(이번엔 넘김)·미루기(날짜)·접기(휴지통, 한 번 더 확인)
    function handBox(card) {
        const box = $('#gtd-hand'), h = card && card.handoff;
        if (!h || isSug(card)) { box.hidden = true; return; }
        box.hidden = false;
        box.classList.toggle('is-ask', !!h.ask);
        box.innerHTML = `<div class="gtd-hand-q">'${esc(card.title)}'은 ${esc(h.to.join('·'))}에서 ${h.age == null ? '' : h.age + '일째 '}진행 중입니다.
            ${h.ask ? '계속·미루기·접기 중 어떻게 할까요?' : '그쪽에서 처리하면 회차에서 빠집니다.'}</div>
            <div class="gtd-hand-a"><button type="button" data-hd="keep">계속</button><button type="button" data-hd="later">미루기…</button>
            <button type="button" data-hd="fold">접기</button></div>`;
    }
    function handAct(b) {
        const k = b.dataset.hd, a = $('#gtd-hand .gtd-hand-a');
        if (k === 'keep') act({ action: 'skip', label: '계속' });
        else if (k === 'later') quick('set_when');
        else if (k === 'fold') a.innerHTML = '<span class="gtd-hand-c">휴지통으로 보낼까요?</span><button type="button" class="is-danger" data-hd="yes">네</button><button type="button" data-hd="no">아니요</button>';
        else if (k === 'yes') act({ action: 'trash', label: '접기' });
        else handBox(S.cur);
    }

    function fmtTime(ts) {
        if (!ts) return '';
        return ts.slice(5, 10).replace('-', '/') + ' ' + ts.slice(11, 16);
    }

    function renderThread(chat, err, actions) {
        const th = $('#gtd-thread');
        const parts = [];
        const inChat = new Set();      // 대화로 처리한 것은 그 답에 결과와 되돌리기 단추를 붙인다(아래 처리 줄에서는 뺀다)
        (chat || []).forEach((m, i) => {
            const rc = (m.role === 'assistant' && m.recs) || {};
            const a = rc.done && (actions || []).find((x) => x.id === rc.done);
            if (a) inChat.add(a.id);
            const btn = a && a.undone ? '<div class="gtd-msg-b">(되돌림)</div>'
                : a && a.undoable ? `<div class="gtd-msg-b"><button type="button" data-tundo="${a.id}">되돌리기</button></div>`
                    : rc.confirm && i === chat.length - 1
                        ? '<div class="gtd-msg-b"><button type="button" data-say="네">네</button><button type="button" data-say="아니요">아니요</button></div>' : '';
            parts.push(`<div class="gtd-msg ${m.role === 'user' ? 'is-u' : 'is-a'}">${esc(m.text)}${btn}<span class="gtd-msg-t">${fmtTime(m.ts)}</span></div>`);
        });
        (actions || []).filter((a) => !inChat.has(a.id)).reverse().forEach((a) => {
            parts.push(`<div class="gtd-msg is-sys">${fmtTime(a.ts)} ${esc(a.kind)} · ${esc(a.detail)}${a.undone ? ' (되돌림)' : ''}</div>`);
        });
        if (err) parts.push(`<div class="gtd-msg is-err">${esc(err)}</div>`);
        // 추천은 눌러야 받는다(누를 때마다 구독 5시간 한도를 조금 쓴다)
        if (!(chat || []).some((m) => m.role === 'assistant') && !err) {
            parts.push('<button type="button" class="gtd-ask-rec primary-btn" id="gtd-ask-rec">Claude 추천 받기</button>' +
                `<div class="gtd-msg is-sys">${isSug(S.cur)
                    ? '누르면 Claude 가 넣을지, 넣는다면 어디(Inbox·다음행동·U10·U30·프로젝트·날짜)에 둘지 추천합니다. 아래 단추로 바로 처리해도 됩니다.'
                    : '누르면 Claude 가 처리 방법을 추천합니다. 아래 단추로 바로 처리해도 됩니다.'}</div>`);
        }
        th.innerHTML = parts.join('');
        th.scrollTop = th.scrollHeight;
        const last = (chat || []).filter((m) => m.role === 'assistant').pop();
        const rr = last && last.recs ? last.recs : null;
        renderRecs(rr ? (rr.recs || rr) : [], rr && rr.summary);
    }

    function recDesc(r) {
        if (r.target) {
            const t = ((S.item && S.item.open_todos) || []).find((x) => x.id === r.target);
            return `'${t ? t.name : '남은 할 일'}' · ` + recDesc(Object.assign({}, r, { target: '' }));
        }
        switch (r.action) {
        case 'complete': return '완료 처리';
        case 'next_action': return `제목을 '${r.title}' 로 · ${placeLabel(r.to)}`;
        case 'add_next': return `프로젝트에 '${r.title}' 추가` + (r.date ? ` · ${r.date}` : '');
        case 'set_when': return `${r.date} 에 할 일로`;
        case 'someday': return 'Someday 로 옮김';
        case 'move': return placeLabel(r.to) + ' 로 옮김';
        case 'trash': return 'Things 휴지통으로(되살릴 수 있음)';
        case 'skip': return '이번엔 넘어감';
        case 'accept': return (r.title ? `'${r.title}' 로 ` : '') + (r.to && r.to !== 'inbox' ? placeLabel(r.to) : 'Inbox') + '에 넣기' + (r.date ? ` · ${r.date}` : '');
        case 'reject': return '넣지 않음(다시 제안하지 않음)';
        case 'place': return '6블록 빈 칸 후보 보기' + (r.date ? ` · ${r.date}부터` : '');
        default: return '';
        }
    }
    function placeLabel(to) {
        if (!to) return '';
        const [k, ...rest] = to.split(':');
        const v = rest.join(':');
        return ({ project: '프로젝트 ', area: '영역 ', list: '' }[k] || '') + v;
    }

    // 상담을 거쳤으면 처리 요약 칸을 보여 준다(고칠 수 있음). 처리 내역과 Things 메모 끝에 한 줄로 남는다
    function renderRecs(recs, summary) {
        S.summary = summary || '';
        const sum = S.summary ? `<label class="gtd-sum"><span>처리 요약 · 처리 내역과 Things 메모에 남습니다(휴지통 제외), 고쳐도 됩니다</span>
            <textarea id="gtd-sum" rows="2" maxlength="300">${esc(S.summary)}</textarea></label>` : '';
        $('#gtd-recs').innerHTML = sum + (recs || []).map((r, i) => `<button type="button" class="gtd-rec" data-i="${i}">
            <span class="gtd-rec-l">${i === 0 ? '추천 · ' : ''}${esc(r.label || KIND_LABEL[r.action])}</span>
            <span class="gtd-rec-d">${esc(recDesc(r))}</span></button>`).join('');
        S.recs = recs || [];
    }

    function setBusy(on, msg) {
        S.busy = on;
        $('#gtd-panel').classList.toggle('is-busy', on);
        $('.gtd-think', $('#gtd-thread')) && $('.gtd-think', $('#gtd-thread')).remove();
        if (on) {
            $('#gtd-thread').insertAdjacentHTML('beforeend',
                `<div class="gtd-think"><span class="gtd-dots"><i></i><i></i><i></i></span>${esc(msg)}</div>`);
            $('#gtd-thread').scrollTop = $('#gtd-thread').scrollHeight;
        }
    }

    async function send(text) {
        if (!S.cur || S.busy) return;
        const card = S.cur;
        if (text) {
            $('#gtd-thread').insertAdjacentHTML('beforeend', `<div class="gtd-msg is-u">${esc(text)}</div>`);
        }
        setBusy(true, `Claude(${$('#gtd-model').value})가 생각하는 중… 보통 10~40초`);
        const d = await postJSON('/gtd/api/chat', { id: card.id, text, rule: card.rule, age: card.age,
            grp: grpOf(card, {}), summary: ($('#gtd-sum') && $('#gtd-sum').value.trim()) || '' });
        if (S.cur !== card) { S.busy = false; if (d.action) { markDone(d.action); renderCards(); refreshSide(); } return; }
        setBusy(false);
        if (!d.ok) {
            const again = await api('/gtd/api/item/' + encodeURIComponent(card.id));
            if (S.cur !== card) return;
            renderThread(again.ok ? again.chat : [], d.error + (text ? ' 보낸 글은 남아 있으니 빈칸으로 보내기를 누르면 다시 묻습니다.' : ''),
                again.ok ? again.actions : []);
            return;
        }
        // 말로 처리됐다: 목록·배지는 단추로 처리한 것과 같게 맞추고, 결과를 보도록 이 할 일은 열어 둔다
        if (d.action) { markDone(d.action); renderCards(); refreshSide(); closeQ(); }
        S.busy = true;      // 다시 읽는 동안 또 보내면 늦게 온 답이 새 대화를 덮는다
        const again = await api('/gtd/api/item/' + encodeURIComponent(card.id));
        S.busy = false;
        if (S.cur !== card) return;     // 다시 읽는 사이 다른 할 일을 열었으면 그 화면을 덮지 않는다
        renderThread(d.chat, null, again.ok ? again.actions : d.action ? [d.action] : []);
        if (!d.action) return;
        if (!again.ok || !again.item || isSug(card)) return;
        const it = S.item = again.item;
        $('#gtd-ph-title').textContent = it.name;
        $$('#gtd-quick button').forEach((b) => { b.disabled = it.status !== 'open' || it.list === 'Trash'; });
        if (it.kind === 'project') renderProjTodos(card, it.open_todos || []);
        if (d.action.action === 'place') loadPlace('', false);
    }

    async function act(rec, cardArg) {
        const card = cardArg || S.cur;
        if (!card || S.busy) return;
        if (rec.action === 'place') { loadPlace(rec.date || '', true); return; }   // 추천의 '칸에 넣기'는 후보를 연다
        if (cardArg && S.cur !== cardArg) {
            // 목록 카드의 단추로 바로 처리: 상담 칸을 열지 않고 반영한다
            S.busy = true;
            const d = await postJSON('/gtd/api/act', Object.assign({ id: card.id, rule: card.rule, summary: '', grp: grpOf(card, rec) }, rec));
            S.busy = false;
            if (!d.ok) { toast(d.error); if (d.status === 404 || d.status === 409) loadCandidates(true); return; }
            showUndo(d.action);
            markDone(d.action);
            renderCards();
            refreshSide();
            return;
        }
        setBusy(true, 'Things 에 반영하는 중…');
        const sumEl = $('#gtd-sum');
        const summary = sumEl ? sumEl.value.trim() : '';
        const d = await postJSON('/gtd/api/act', Object.assign({ id: card.id, rule: card.rule, summary, grp: grpOf(card, rec) }, rec));
        setBusy(false);
        if (d.ok && d.warn) toast(d.warn);
        if (!d.ok) {
            $('#gtd-thread').insertAdjacentHTML('beforeend', `<div class="gtd-msg is-err">${esc(d.error)}</div>`);
            $('#gtd-thread').scrollTop = $('#gtd-thread').scrollHeight;
            // 이미 완료·삭제됐거나 Things 에 없으면 목록을 새로 읽어 바로잡는다
            if (d.status === 404 || d.status === 409) loadCandidates(true);
            return;
        }
        showUndo(d.action);
        markDone(d.action);
        closeQ();
        // 프로젝트 안 할 일을 처리했거나 프로젝트에 할 일을 더했으면 그 프로젝트를 다시 연다(남은 할 일 새로)
        if (card.parent || (card.rule === 'project' && (rec.target || rec.action === 'add_next'))) {
            openItem(card.parent || card);
            refreshSide();
            return;
        }
        // 처리한 카드는 그 묶음 맨 아래로 내려 흐리게 두고, 같은 묶음의 다음 열린 카드로 넘어간다
        const next = openOf(S.group).find((x) => x.id !== card.id);
        if (next) openItem(next); else { S.cur = null; showPanel(false); }
        renderCards();
        refreshSide();
    }

    // 메뉴의 GTD 배지 = 회차 묶음에서 아직 처리 안 한 수(처리하면 바로 줄인다)
    function updateBadge() {
        const n = openOf('daily').length;
        $$('.gtd-badge').forEach((b) => { b.textContent = n; b.hidden = !n; });
        $$('.gtd-badge-sr').forEach((b) => { b.textContent = n ? `, 오늘 처리할 일 ${n}건` : ''; });
    }

    // 처리한 묶음: 프로젝트 안 할 일(또는 프로젝트에 더한 할 일)은 그 프로젝트 칸, 나머지는 카드를 연 묶음
    function grpOf(card, rec) {
        if (card.parent) return 'projects/' + card.parent.id;
        if (card.rule === 'project' && (rec.target || rec.action === 'add_next')) return 'projects/' + card.id;
        return card._g || S.group;
    }

    function markDone(a) {
        if (!S.data) return;
        S.data.done_list.push(a);
        S.justDone = a.id;
        updateCounts();
    }

    // 제안을 Things 에 바로 넣는 기본값: Inbox, 언제쯤이 오늘 이후면 그날로
    function sugAccept(card) {
        const today = new Date(Date.now() + 9 * 36e5).toISOString().slice(0, 10);
        const rec = { action: 'accept', label: 'Things에 넣기', to: 'inbox', check_only: chkOf(card) };
        if (card.when_hint && card.when_hint >= today) rec.date = card.when_hint;
        return rec;
    }

    // ---------------- 직접 처리(빠른 단추) ----------------
    function places() {
        const pa = S.pa || { projects: [], areas: [] };
        const out = [['area:🔝다음행동', '🔝다음행동(영역)'], ['project:U10', 'U10 (10분 일)'], ['project:U30', 'U30 (30분 일)']];
        pa.projects.forEach((p) => { if (p !== 'U10' && p !== 'U30') out.push(['project:' + p, '프로젝트 · ' + p]); });
        pa.areas.forEach((a) => { if (a !== '🔝다음행동') out.push(['area:' + a, '영역 · ' + a]); });
        out.push(['list:Anytime', 'Anytime'], ['list:Inbox', 'Inbox']);
        return out;
    }

    function openQ(q) {
        const f = $('#gtd-qform'), inp = $('#gtd-qinput'), sel = $('#gtd-qto'), dt = $('#gtd-qdate');
        f.hidden = false;
        f.dataset.q = q;
        inp.hidden = false; sel.hidden = true; dt.hidden = true;
        const ck = $('#gtd-qchk');      // 새 할 일을 넣는 칸(프로젝트 할 일 추가·제안 넣기)에서만 보인다
        ck.hidden = true; $('input', ck).checked = false;
        if (q === 'next_action' && S.item && S.item.kind === 'project') {
            $('#gtd-qlabel').textContent = '이 프로젝트에 넣을 할 일(동사로 끝나게) · 날짜는 비우면 날짜 없이';
            inp.type = 'text'; inp.value = '';
            dt.hidden = false; dt.value = '';
            ck.hidden = false;
        } else if (q === 'accept') {
            $('#gtd-qlabel').textContent = '넣을 제목 · 둘 곳 · 날짜(비우면 날짜 없이)';
            inp.type = 'text'; inp.value = S.cur ? S.cur.title : '';
            sel.hidden = false; dt.hidden = false;
            sel.innerHTML = [['inbox', 'Inbox']].concat(places().filter(([v]) => v.startsWith('project:') || v.startsWith('area:')))
                .map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join('');
            dt.value = S.cur && S.cur.when_hint ? S.cur.when_hint : '';
            ck.hidden = false; $('input', ck).checked = !!(S.cur && chkOf(S.cur));
        } else if (q === 'next_action') {
            $('#gtd-qlabel').textContent = S.item && S.item.kind === 'project'
                ? '이 프로젝트의 다음 행동(동사로 시작하는 몸 동작)' : '다음 행동으로 바꿀 제목과 둘 곳';
            inp.type = 'text'; inp.value = S.item && S.item.kind === 'project' ? '' : (S.cur ? S.cur.title : '');
            if (!(S.item && S.item.kind === 'project')) {
                sel.hidden = false;
                sel.innerHTML = places().map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join('');
            }
        } else if (q === 'set_when') {
            $('#gtd-qlabel').textContent = '할 날짜 · 그날 Things 오늘 목록에 뜹니다. 6블록 칸과 이어진 할 일이면 연동이 그 칸도 새 날짜로 옮길 수 있습니다.';
            inp.type = 'date';
            const t = new Date(Date.now() + 864e5 + 9 * 36e5);
            inp.value = t.toISOString().slice(0, 10);
        } else if (q === 'move') {
            $('#gtd-qlabel').textContent = '옮길 곳(위임은 대기중, 참고자료는 3. Resource)';
            inp.hidden = true; sel.hidden = false;
            sel.innerHTML = places().map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join('');
        }
        (inp.hidden ? sel : inp).focus();
    }
    function closeQ() { $('#gtd-qform').hidden = true; }

    function quick(q) {
        if (['complete', 'someday', 'trash', 'skip'].includes(q)) {
            act({ action: q, label: KIND_LABEL[q] });
            return;
        }
        openQ(q);
    }

    // ---------------- 되돌리기 ----------------
    // ---------------- 6블록 칸 배치(상담창) ----------------
    // 승인 대기 배치안이 있으면 승인·다른 칸·안 함, 없으면 '칸에 넣기…' → 날짜 → 빈 허용 칸 후보(연동 엔진 규칙) → 고르면 바로 넣기
    const PLACE_H = '<div class="gtd-place-h">6블록 칸</div>';
    function slotTxt(k, p) {
        const [d, b] = k.split('/');
        const x = new Date(d + 'T00:00:00+09:00');
        return `${x.getMonth() + 1}/${x.getDate()}(${'일월화수목금토'[x.getDay()]}) ${b}` + (p && p.start ? ` ${p.start}` : '');
    }
    async function loadPlace(day, withOpts) {
        const box = $('#gtd-place'), card = S.cur;
        if (!card || isSug(card) || !S.item || S.item.kind !== 'todo') { box.hidden = true; return; }
        box.hidden = false;
        if (withOpts) box.innerHTML = PLACE_H + '<p class="gtd-place-m">빈 칸을 찾는 중…</p>';
        const q = day ? `?day=${day}&opts=1` : (withOpts ? '?opts=1' : '');
        const d = await api('/gtd/api/place/' + encodeURIComponent(card.id) + q);
        if (S.cur !== card) return;
        S.place = d;
        if (withOpts && d.ok) box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        renderPlace(d);
    }
    function renderPlace(d) {
        const box = $('#gtd-place');
        if (!d.ok) { box.innerHTML = PLACE_H + `<p class="gtd-place-m">${esc(d.error)}</p>`; return; }
        if (d.check_only) { box.innerHTML = PLACE_H + '<p class="gtd-place-m">확인용 할 일이라 칸에 넣지 않습니다.</p>'; return; }
        let h = PLACE_H;
        (d.placed || []).forEach((ks) => {
            if (ks.length) h += `<p class="gtd-place-m">오늘 넣은 칸 · ${ks.map((k) => esc(slotTxt(k))).join(', ')}</p>`;
        });
        (d.pending || []).forEach((p) => {
            const where = p.slots.length ? p.slots.map((s) => esc(slotTxt(s.slot, s))).join(' · ') : esc(p.reason);
            h += `<div class="gtd-place-p"><div class="gtd-place-t">승인 대기 배치안 · ${where}</div>
                <div class="gtd-place-a">${p.slots.length ? `<button type="button" class="is-primary" data-pp="approve" data-pid="${p.pid}">승인</button>` : ''}
                <button type="button" data-pp="other">다른 칸</button>
                <button type="button" data-pp="reject" data-pid="${p.pid}">안 함</button></div></div>`;
        });
        if (d.options) {
            const day = d.from || '';
            h += `<div class="gtd-place-row"><label>이 날부터 <input type="date" id="gtd-place-day" value="${esc(day)}"></label>
                <span class="gtd-place-m">${d.need}칸${d.btag ? ' · ' + esc(d.btag) + ' 만' : ''}</span></div>`;
            h += d.options.length ? '<div class="gtd-place-o">' + d.options.map((o, i) =>
                `<button type="button" data-po="${i}">${esc(d.labels[i])}</button>`).join('') + '</div>'
                : '<p class="gtd-place-m">이 날부터 7일 안에 넣을 수 있는 빈 칸이 없습니다.</p>';
            if (!d.work_cal) h += '<p class="gtd-place-m">업무 캘린더를 못 읽어 평일 B2~B4 는 후보에서 뺐습니다.</p>';
        } else if (!(d.pending || []).length) {
            h += '<div class="gtd-place-a"><button type="button" data-pp="other">칸에 넣기…</button></div>';
        }
        box.innerHTML = h;
    }
    async function placePick(i) {
        const d = S.place, card = S.cur;
        if (!d || !d.options || !d.options[i] || !card || S.busy) return;
        S.busy = true;
        $$('#gtd-place button').forEach((b) => { b.disabled = true; });
        const r = await postJSON('/gtd/api/place', { id: card.id, slots: d.options[i].map((p) => p.slot), grp: grpOf(card, {}),
            summary: ($('#gtd-sum') && $('#gtd-sum').value.trim()) || '' });
        S.busy = false;
        if (!r.ok) { toast(r.error); loadPlace(d.from, true); return; }
        toast('칸에 넣었습니다: ' + r.action.detail);
        showUndo(r.action);
        markDone(r.action);
        renderCards();
        loadPlace('', false);
    }
    async function placePending(btn) {
        if (btn.dataset.pp === 'other') { loadPlace('', true); return; }
        btn.disabled = true;
        const r = await postJSON('/gtd/api/place/pending/' + btn.dataset.pid, { decision: btn.dataset.pp });
        toast(r.ok ? r.msg : r.error);
        loadPlace('', false);
    }

    function showUndo(a) {
        S.lastAction = a;
        $('#gtd-undo-t').textContent = `${a.kind} · ${a.title}`;
        $('#gtd-undo').hidden = false;
        clearTimeout(showUndo._t);
        showUndo._t = setTimeout(() => { $('#gtd-undo').hidden = true; }, 12000);
    }
    async function undo(aid) {
        const d = await postJSON('/gtd/api/undo/' + aid, {});
        $('#gtd-undo').hidden = true;
        if (!d.ok) { toast(d.error); return; }
        toast('되돌렸습니다: ' + d.action.title + (d.warn ? ' · ' + d.warn : ''));
        await loadCandidates(true);
        refreshSide();
    }

    // ---------------- 통계 ----------------
    function svgEl(tag, attrs, text) {
        const a = Object.entries(attrs).map(([k, v]) => `${k}="${esc(v)}"`).join(' ');
        return `<${tag} ${a}>${text != null ? esc(text) : ''}</${tag}>`;
    }

    // 눈금 4칸이 정수로 떨어지는 최댓값(간격을 1·2·5 단위로 고른다)
    function niceMax(v) {
        const raw = Math.max(1, v) / 4;
        const p = Math.pow(10, Math.floor(Math.log10(raw)));
        for (const m of [1, 2, 5, 10]) if (m * p >= raw) return Math.max(4, m * p * 4);
        return 40 * p;
    }

    function drawWeeks(d) {
        const box = $('#gtd-chart');
        const W = Math.max(280, box.clientWidth || 600), H = 220, L = 30, R = 6, T = 18, B = 24;
        const n = d.weeks.length, max = niceMax(Math.max(1, ...d.weeks.map((w) => w.total)));
        const cw = (W - L - R) / n, bw = Math.min(40, cw * 0.62);
        const y = (v) => T + (H - T - B) * (1 - v / max);
        let s = '';
        for (let i = 0; i <= 4; i++) {
            const v = max * i / 4, yy = y(v);
            s += svgEl('line', { class: 'gl', x1: L, x2: W - R, y1: yy, y2: yy });
            s += svgEl('text', { x: L - 6, y: yy + 4, 'text-anchor': 'end' }, String(Math.round(v)));
        }
        d.weeks.forEach((w, i) => {
            const x = L + cw * i + (cw - bw) / 2;
            let acc = 0, segs = '';
            const parts = KINDS.filter((k) => w[k] > 0);
            parts.forEach((k, j) => {
                const y1 = y(acc + w[k]), y0 = y(acc);
                const top = j === parts.length - 1;
                // 조각 사이 2px 간격(바탕색), 맨 위 조각만 위쪽 모서리를 둥글게
                const h = Math.max(1, y0 - y1 - (j > 0 ? 2 : 0));
                const yy = y1;
                if (top) {
                    const r = Math.min(4, h, bw / 2);
                    segs += `<path class="seg" fill="${KIND_COLOR[k]}" d="M${x},${yy + h} V${yy + r} Q${x},${yy} ${x + r},${yy} H${x + bw - r} Q${x + bw},${yy} ${x + bw},${yy + r} V${yy + h} Z"></path>`;
                } else {
                    segs += svgEl('rect', { class: 'seg', x, y: yy, width: bw, height: h, fill: KIND_COLOR[k] });
                }
                acc += w[k];
            });
            const every = Math.ceil(40 / cw);   // 좁은 폭에서는 몇 주 걸러 날짜를 쓴다(이번 주는 늘 쓴다)
            const showLbl = (n - 1 - i) % every === 0;
            s += `<g class="col" data-i="${i}">${svgEl('rect', { class: 'hit', x: L + cw * i, y: T - 14, width: cw, height: H - T - B + 14 })}${segs}` +
                (w.total ? svgEl('text', { class: 'tot', x: x + bw / 2, y: y(w.total) - 4, 'text-anchor': 'middle' }, String(w.total)) : '') +
                (showLbl ? svgEl('text', { x: x + bw / 2, y: H - 6, 'text-anchor': 'middle' }, (i === n - 1 ? '이번 주' : w.label)) : '') + '</g>';
        });
        box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${s}</svg>`;
        box.setAttribute('aria-label', '주별 처리 건수: ' + d.weeks.map((w) => `${w.label} ${w.total}건`).join(', '));
        $$('.col', box).forEach((g) => {
            const show = (ev) => {
                $$('.col', box).forEach((c) => c.classList.toggle('is-h', c === g));
                const w = d.weeks[+g.dataset.i];
                const tip = $('#gtd-tip');
                tip.innerHTML = `<b>${w.week} 주 · ${w.total}건</b>` + KINDS.map((k) =>
                    `<div><span><i style="background:${KIND_COLOR[k]}"></i>${KIND_LABEL[k]}</span><span>${w[k]}</span></div>`).join('');
                tip.hidden = false;
                const host = $('.gtd-stats').getBoundingClientRect();
                const pt = ev.touches ? ev.touches[0] : ev;
                let left = pt.clientX - host.left + 12;
                if (left + 170 > host.width) left = pt.clientX - host.left - 170;
                tip.style.left = Math.max(4, left) + 'px';
                tip.style.top = (pt.clientY - host.top - 20) + 'px';
            };
            g.addEventListener('mousemove', show);
            g.addEventListener('touchstart', show, { passive: true });
        });
        box.onmouseleave = () => { $('#gtd-tip').hidden = true; $$('.col', box).forEach((c) => c.classList.remove('is-h')); };
    }

    function drawWeekday(d) {
        const max = Math.max(1, ...d.weekday);
        $('#gtd-wd').innerHTML = '월화수목금토일'.split('').map((k, i) =>
            `<div class="gtd-wd-c" title="${k}요일 ${d.weekday[i]}건"><span class="gtd-wd-n">${d.weekday[i]}</span>` +
            `<div class="gtd-wd-b" style="height:${Math.round(70 * d.weekday[i] / max)}%"></div><span>${k}</span></div>`).join('');
    }

    function drawInbox(d) {
        const box = $('#gtd-inbox');
        const pts = d.inbox;
        if (pts.length < 2) {
            box.innerHTML = `<p class="gtd-nodata">${pts.length ? `오늘 Inbox ${pts[0].inbox}건. ` : ''}이 탭을 여는 날마다 하나씩 쌓여 추이가 그려집니다.</p>`;
            return;
        }
        const W = Math.max(240, box.clientWidth || 400), H = 110, L = 28, R = 8, T = 10, B = 20;
        const vals = pts.map((p) => p.inbox), max = niceMax(Math.max(...vals)), min = 0;
        const x = (i) => L + (W - L - R) * i / (pts.length - 1);
        const y = (v) => T + (H - T - B) * (1 - (v - min) / (max - min || 1));
        let s = '';
        [0, max / 2, max].forEach((v) => {
            s += svgEl('line', { class: 'gl', x1: L, x2: W - R, y1: y(v), y2: y(v) });
            s += svgEl('text', { x: L - 5, y: y(v) + 4, 'text-anchor': 'end' }, String(Math.round(v)));
        });
        s += `<polyline class="ln" points="${pts.map((p, i) => `${x(i)},${y(p.inbox)}`).join(' ')}"></polyline>`;
        const lastI = pts.length - 1;
        s += svgEl('circle', { class: 'dt', cx: x(lastI), cy: y(pts[lastI].inbox), r: 4 });
        s += svgEl('text', { x: L, y: H - 4 }, pts[0].day.slice(5).replace('-', '/'));
        s += svgEl('text', { x: W - R, y: H - 4, 'text-anchor': 'end' }, pts[lastI].day.slice(5).replace('-', '/') + ` · ${pts[lastI].inbox}건`);
        pts.forEach((p, i) => { s += `<circle cx="${x(i)}" cy="${y(p.inbox)}" r="9" fill="transparent"><title>${esc(p.day)} Inbox ${p.inbox}건</title></circle>`; });
        box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Inbox 개수 추이">${s}</svg>`;
    }

    function drawTable(d) {
        const head = '<tr><th>주(월요일)</th>' + KINDS.map((k) => `<th>${KIND_LABEL[k]}</th>`).join('') + '<th>합계</th></tr>';
        const rows = d.weeks.map((w) => `<tr><td>${w.week}</td>${KINDS.map((k) => `<td>${w[k]}</td>`).join('')}<td><b>${w.total}</b></td></tr>`).join('');
        $('#gtd-table').innerHTML = `<div class="tw"><table>${head}${rows}</table></div>`;
    }

    let lastStats = null;
    async function loadStats() {
        const d = await api('/gtd/api/stats');
        if (!d.ok) { $('#gtd-chart').innerHTML = `<p class="gtd-nodata">${esc(d.error || '통계를 읽지 못했습니다')}</p>`; return; }
        lastStats = d;
        const tiles = $('#gtd-tiles');
        $('[data-k="this_week"]', tiles).textContent = d.this_week;
        $('[data-k="last_week"]', tiles).textContent = d.last_week;
        $('[data-k="avg"]', tiles).textContent = d.avg;
        $('#gtd-legend').innerHTML = KINDS.map((k) => `<span><i style="background:${KIND_COLOR[k]}"></i>${KIND_LABEL[k]}</span>`).join('');
        $('#gtd-stat-sub').textContent = `최근 12주 · Things 완료 + 이 탭에서 처리한 것 · 이번 주 상담 ${d.consults}건` +
            (d.log_error ? ` · ${d.log_error}` : '');
        drawWeeks(d); drawWeekday(d); drawInbox(d); drawTable(d);
    }

    // ---------------- 처리 내역 ----------------
    async function loadHist(append) {
        const h = S.hist;
        if (!append) h.offset = 0;
        const qs = new URLSearchParams({ q: h.q, kind: h.kind, offset: h.offset, limit: 30 });
        const d = await api('/gtd/api/history?' + qs);
        const box = $('#gtd-hist-list');
        if (!d.ok) { box.innerHTML = `<p class="gtd-nodata">${esc(d.error)}</p>`; return; }
        h.items = append ? (h.items || []).concat(d.items) : d.items;
        h.offset += d.items.length;
        $('#gtd-more').hidden = !d.more;
        if (!h.items.length) { box.innerHTML = '<p class="gtd-nodata">해당하는 내역이 없습니다.</p>'; return; }
        let day = '', html = '';
        const wk = '일월화수목금토';
        h.items.forEach((x) => {
            if (x.day !== day) {
                day = x.day;
                html += `<div class="gtd-day">${+day.slice(5, 7)}월 ${+day.slice(8, 10)}일 (${wk[new Date(day + 'T12:00:00Z').getUTCDay()]})</div>`;
            }
            html += `<div class="gtd-hrow"><span class="gtd-k"><i style="background:${KIND_COLOR[x.action] || 'var(--border-strong)'}"></i>${esc(x.kind)}</span>
                <div class="gtd-ht">${esc(x.title)}${x.detail || x.summary ? `<div class="gtd-hd">${esc(x.detail)}${x.summary ? ' · ' + esc(x.summary) : ''}</div>` : ''}</div>
                <div class="gtd-hr">${x.src === 'things' ? 'Things' : x.src === 'chat' ? '대화' : 'GTD 탭'} ${esc((x.ts || '').slice(11, 16))}${x.undoable ? ` <button type="button" data-undo="${x.id}">되돌리기</button>` : ''}</div></div>`;
        });
        box.innerHTML = html;
    }

    // 폰 폭에서는 통계·내역 칸을 숨기므로 읽지도 않는다(넓어지면 그때 읽는다)
    const PHONE = matchMedia('(max-width: 640px)');
    let sideStale = true;
    function refreshSide() {
        if (PHONE.matches) { sideStale = true; return; }
        sideStale = false;
        loadStats();
        loadHist(false);
    }
    PHONE.addEventListener('change', () => { if (!PHONE.matches && sideStale) refreshSide(); });

    // ---------------- 이벤트 ----------------
    function bind() {
        $('.gtd-seg').addEventListener('click', (e) => {
            const b = e.target.closest('[data-g]');
            if (!b) return;
            S.group = b.dataset.g;
            S.editing = null;
            renderCards._touched = true;
            renderCards();
        });
        $('#gtd-cards').addEventListener('submit', (e) => {
            const f = e.target.closest('.gtd-recf');
            if (f) { e.preventDefault(); recSave(f); }
        });
        $('#gtd-cards').addEventListener('click', (e) => {
            const u = e.target.closest('[data-undo]');
            if (u) { u.disabled = true; undo(+u.dataset.undo); return; }
            const pn = e.target.closest('[data-placenew]');      // 제안을 넣은 직후: 새 할 일을 열어 칸 지정
            if (pn) { openItem({ id: pn.dataset.placenew, title: pn.dataset.title, where: 'Inbox', rule: 'inbox', age: 0 }); return; }
            const re = e.target.closest('[data-re]');
            if (re) { recEdit(re.dataset.re, re.dataset.id, re); return; }
            const ch = e.target.closest('[data-chk]');
            if (ch) { (S.chk = S.chk || {})[ch.dataset.id] = ch.dataset.chk === '1'; renderCards(); return; }
            const sa = e.target.closest('[data-sa]');
            if (sa) {
                const c = findCard(sa.dataset.id);
                if (!c || doneIds().has(c.id)) return;
                sa.disabled = true;
                act(sa.dataset.sa === 'accept' ? sugAccept(c) : { action: 'reject', label: '안 함' }, c)
                    .finally(() => { sa.disabled = false; });
                return;
            }
            const b = e.target.closest('.gtd-cardi');
            if (!b) return;
            const c = findCard(b.dataset.id);
            if (c) openItem(c);
        });
        $('#gtd-reload').addEventListener('click', () => loadCandidates(true));
        $('#gtd-place').addEventListener('click', (e) => {
            const o = e.target.closest('[data-po]');
            if (o) { placePick(+o.dataset.po); return; }
            const p = e.target.closest('[data-pp]');
            if (p) placePending(p);
        });
        $('#gtd-place').addEventListener('change', (e) => {
            if (e.target.id === 'gtd-place-day' && e.target.value) loadPlace(e.target.value, true);
        });
        $('#gtd-back').addEventListener('click', () => { S.cur = null; showPanel(false); renderCards(); });
        $('#gtd-parent').addEventListener('click', () => { if (S.cur && S.cur.parent) openItem(S.cur.parent); });
        $('#gtd-thread').addEventListener('click', (e) => {
            if (e.target.closest('#gtd-ask-rec')) send('');
            const say = e.target.closest('[data-say]'), un = e.target.closest('[data-tundo]');
            if (say) send(say.dataset.say);
            if (un && !S.busy) { un.disabled = true; const c = S.cur; undo(+un.dataset.tundo).then(() => { if (S.cur === c) openItem(c); }); }
        });
        $('#gtd-hand').addEventListener('click', (e) => {
            const b = e.target.closest('[data-hd]');
            if (b && !S.busy) handAct(b);
        });
        $('#gtd-recs').addEventListener('click', (e) => {
            const b = e.target.closest('.gtd-rec');
            if (b) act(S.recs[+b.dataset.i]);
        });
        $('#gtd-quick').addEventListener('click', (e) => {
            const b = e.target.closest('[data-q]');
            if (b) quick(b.dataset.q);
        });
        $('#gtd-squick').addEventListener('click', (e) => {
            const b = e.target.closest('[data-sq]');
            if (!b || !S.cur) return;
            if (b.dataset.sq === 'accept') act(sugAccept(S.cur));
            else if (b.dataset.sq === 'reject') act({ action: 'reject', label: '안 함' });
            else openQ('accept');
        });
        $('#gtd-qcancel').addEventListener('click', closeQ);
        $('#gtd-qform').addEventListener('submit', (e) => {
            e.preventDefault();
            const q = e.currentTarget.dataset.q, v = $('#gtd-qinput').value.trim(), to = $('#gtd-qto').value;
            if (q === 'next_action') {
                if (!v) { $('#gtd-qinput').focus(); return; }
                const dv = $('#gtd-qdate').value;
                act(S.item && S.item.kind === 'project'
                    ? Object.assign({ action: 'add_next', title: v, check_only: $('#gtd-qchk input').checked }, dv ? { date: dv } : {})
                    : { action: 'next_action', title: v, to });
            } else if (q === 'set_when') {
                if (!/^\d{4}-\d{2}-\d{2}$/.test(v)) { $('#gtd-qinput').focus(); return; }
                act({ action: 'set_when', date: v });
            } else if (q === 'move') {
                act({ action: 'move', to });
            } else if (q === 'accept') {
                const rec = { action: 'accept', to, check_only: $('#gtd-qchk input').checked };
                if (S.cur) (S.chk = S.chk || {})[S.cur.id] = rec.check_only;
                if (v && S.cur && v !== S.cur.title) rec.title = v;
                const dv = $('#gtd-qdate').value;
                if (dv) rec.date = dv;
                act(rec);
            }
        });
        const ta = $('#gtd-text');
        $('#gtd-ask').addEventListener('submit', (e) => {
            e.preventDefault();
            const t = ta.value.trim();
            ta.value = '';
            send(t);
        });
        ta.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
                e.preventDefault();
                $('#gtd-ask').requestSubmit();
            }
        });
        $('#gtd-undo-b').addEventListener('click', () => S.lastAction && undo(S.lastAction.id));
        $('#gtd-undo-x').addEventListener('click', () => { $('#gtd-undo').hidden = true; });
        $('#gtd-hist-list').addEventListener('click', (e) => {
            const b = e.target.closest('[data-undo]');
            if (b) { b.disabled = true; undo(+b.dataset.undo); }
        });
        $('#gtd-more').addEventListener('click', () => loadHist(true));
        let qt;
        $('#gtd-q').addEventListener('input', (e) => {
            clearTimeout(qt);
            qt = setTimeout(() => { S.hist.q = e.target.value.trim(); loadHist(false); }, 250);
        });
        $('#gtd-kinds').addEventListener('click', (e) => {
            const b = e.target.closest('[data-k]');
            if (!b) return;
            S.hist.kind = b.dataset.k;
            $$('#gtd-kinds [data-k]').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
            loadHist(false);
        });
        $('#gtd-model').addEventListener('change', async (e) => {
            const body = new URLSearchParams({ gtd_model: e.target.value });
            const d = await api('/settings/save', { method: 'POST', body });
            toast(d.ok ? `상담 모델을 ${e.target.value} 로 바꿨습니다` : '모델 저장 실패');
        });
        let rt;
        window.addEventListener('resize', () => {
            clearTimeout(rt);
            rt = setTimeout(() => { if (lastStats) { drawWeeks(lastStats); drawInbox(lastStats); } }, 150);
            document.body.classList.toggle('gtd-sheet', !$('#gtd-panel').hidden && matchMedia('(max-width: 720px)').matches);
        });
    }

    // ---------------- 끌어서 순서 바꾸기(같은 묶음 안, 남은 항목만) ----------------
    // 마우스는 6px 움직이면, 터치는 0.35초 길게 누른 뒤 끈다. 놓으면 그 묶음 순서를 서버(gtd_order)에 저장한다.
    // Things 는 스크립트로 순서를 못 정하므로 이 순서는 6블록 GTD 안에서만 쓴다.
    function bindDrag() {
        const box = $('#gtd-cards');
        let P = null;           // {el, id, x, y, type, timer, on}
        const NOT = 'button:not(.gtd-cardi), input, textarea, select, a, [data-re], [data-sa], [data-chk]';
        const start = () => {
            P.on = true;
            P.el.classList.add('is-drag');
            box.classList.add('is-dragging');
            if (navigator.vibrate && P.type === 'touch') navigator.vibrate(15);
        };
        box.addEventListener('pointerdown', (e) => {
            if (e.button > 0 || S.editing) return;
            const el = e.target.closest('[data-oid]');
            if (!el || !box.contains(el) || (e.target.closest(NOT) && !e.target.closest('.gtd-cardi'))) return;
            P = { el, id: el.dataset.oid, x: e.clientX, y: e.clientY, type: e.pointerType, on: false, moved: false };
            if (e.pointerType !== 'mouse') P.timer = setTimeout(() => { if (P && !P.moved) start(); }, 350);
        });
        const move = (e) => {
            if (!P) return;
            const dx = e.clientX - P.x, dy = e.clientY - P.y;
            if (!P.on) {
                if (Math.hypot(dx, dy) < 6) return;
                if (P.type === 'mouse') start();
                else { P.moved = true; clearTimeout(P.timer); P = null; return; }     // 길게 누르기 전에 움직이면 스크롤
            }
            e.preventDefault();
            // 손가락·포인터 아래 카드를 찾아 그 앞이나 뒤로 옮긴다(끄는 카드는 잠시 포인터를 통과시킨다)
            P.el.style.pointerEvents = 'none';
            const under = document.elementFromPoint(e.clientX, e.clientY);
            P.el.style.pointerEvents = '';
            const t = under && under.closest('[data-oid]');
            if (!t || t === P.el || !box.contains(t)) return;
            const r = t.getBoundingClientRect();
            t.parentNode.insertBefore(P.el, e.clientY < r.top + r.height / 2 ? t : t.nextSibling);
        };
        const end = () => {
            if (!P) return;
            clearTimeout(P.timer);
            const was = P;
            P = null;
            if (!was.on) return;
            was.el.classList.remove('is-drag');
            box.classList.remove('is-dragging');
            S.dragged = Date.now();          // 끌고 난 뒤 생기는 클릭은 카드 열기로 치지 않는다
            const ids = $$('[data-oid]', box).map((x) => x.dataset.oid);
            const g = S.group, list = listOf(g), byId = new Map(list.map((x) => [x.id, x]));
            const moved = ids.filter((i) => byId.has(i)).map((i) => byId.get(i));
            S.data[g] = moved.concat(list.filter((x) => !ids.includes(x.id)));   // 처리한 것(목록 밖)은 뒤에 그대로
            renderCards();
            postJSON('/gtd/api/order', { grp: g, ids: moved.map((x) => x.id) })
                .then((d) => { if (!d.ok) toast(d.error || '순서를 저장하지 못했습니다'); });
        };
        document.addEventListener('pointermove', move, { passive: false });
        document.addEventListener('pointerup', end);
        document.addEventListener('pointercancel', end);
        // 터치로 끄는 동안에는 화면이 스크롤되지 않게(iOS 는 touchmove 를 막아야 한다)
        document.addEventListener('touchmove', (e) => { if (P && P.on) e.preventDefault(); }, { passive: false });
        box.addEventListener('click', (e) => {
            if (S.dragged && Date.now() - S.dragged < 400) { e.stopPropagation(); e.preventDefault(); }
        }, true);
        box.addEventListener('contextmenu', (e) => { if (P) e.preventDefault(); });   // 길게 누를 때 메뉴가 뜨지 않게
    }

    // 되돌리기 알림은 body 바로 아래로 옮긴다. main 안에 두면 조상의 transform 때문에 position: fixed 가
    // 화면이 아니라 main 기준이 되어 화면 밖(페이지 맨 아래)에 뜬다.
    document.body.appendChild($('#gtd-undo'));
    bind();
    bindDrag();
    loadCandidates(false);
    refreshSide();
})();
