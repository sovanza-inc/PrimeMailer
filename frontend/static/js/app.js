/* ═══════════════════════════════════════════════
   PrimeEmails - Dashboard App
   ═══════════════════════════════════════════════ */

const API = '';  // Same origin
let currentPage = 'dashboard';
let leadsCurrentPage = 0;
const LEADS_PER_PAGE = 50;

// ── Workspace State ──
let activeWorkspace = null;
let allWorkspaces = [];

function getActiveWorkspaceId() {
    return activeWorkspace?.id || localStorage.getItem('active_workspace_id') || '';
}

function setActiveWorkspace(ws) {
    activeWorkspace = ws;
    if (ws) localStorage.setItem('active_workspace_id', ws.id);
    updateWorkspaceUI();
}

function updateWorkspaceUI() {
    if (!activeWorkspace) return;
    document.getElementById('workspaceName').textContent = activeWorkspace.name;
    document.getElementById('workspaceColor').style.background = activeWorkspace.color || '#4f8cff';
}

// ── Navigation ──

document.querySelectorAll('.nav-item').forEach(item => {
    item.addEventListener('click', (e) => {
        e.preventDefault();
        const page = item.dataset.page;
        navigateTo(page);
    });
});

function navigateTo(page, params = {}) {
    currentPage = page;

    const navTarget = page === 'campaign-detail' ? 'campaigns' : page;
    document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));
    const navEl = document.querySelector(`[data-page="${navTarget}"]`);
    if (navEl) navEl.classList.add('active');

    document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
    const pageEl = document.getElementById(`page-${page}`);
    if (pageEl) pageEl.classList.add('active');

    // ── Update URL hash so it's bookmarkable ──
    let hash = '#/' + page;
    if (page === 'campaign-detail' && (params.id || currentCampaignId)) {
        hash = `#/campaign/${params.id || currentCampaignId}`;
    }
    if (location.hash !== hash) {
        history.replaceState(null, '', hash);
    }

    // Update title
    const titles = {
        dashboard: 'Dashboard',
        inbox: 'Inbox',
        accounts: 'Email Accounts',
        leads: 'Leads',
        campaigns: 'Campaigns',
        'campaign-detail': 'Campaign Details',
        analytics: 'Analytics',
        'email-logs': 'Email Logs',
        suppressions: 'Suppressions',
        settings: 'Settings',
    };
    document.getElementById('pageTitle').textContent = titles[page] || page;

    // Load page data
    loadPageData(page);

    // Close sidebar on mobile
    document.getElementById('sidebar').classList.remove('open');
}

function toggleSidebar() {
    document.getElementById('sidebar').classList.toggle('open');
}

// ── Data Loading ──

async function api(endpoint, options = {}) {
    try {
        const wsId = getActiveWorkspaceId();
        const headers = { 'Content-Type': 'application/json', ...options.headers };
        if (wsId) headers['X-Workspace-ID'] = wsId;
        const res = await fetch(`${API}${endpoint}`, { ...options, headers, credentials: 'same-origin' });
        if (res.status === 401) {
            // Session expired or not logged in — redirect to login
            location.href = '/login?next=' + encodeURIComponent(location.pathname);
            throw new Error('Not authenticated');
        }
        if (!res.ok) {
            const err = await res.json().catch(() => ({ detail: res.statusText }));
            throw new Error(err.detail || 'API Error');
        }
        return await res.json();
    } catch (e) {
        console.error(`API Error: ${endpoint}`, e);
        throw e;
    }
}

// ── Auth: user menu, logout, change password ──

async function loadCurrentUser() {
    try {
        const user = await api('/api/auth/me');
        const initials = (user.username || 'A').slice(0, 1).toUpperCase();
        document.getElementById('userAvatar').textContent = initials;
        document.getElementById('userMenuName').textContent = user.username;
    } catch (e) { /* 401 redirect handled by api() */ }
}

function toggleUserMenu() {
    document.getElementById('userDropdown').classList.toggle('open');
}

document.addEventListener('click', (e) => {
    const menu = document.querySelector('.user-menu');
    if (menu && !menu.contains(e.target)) {
        document.getElementById('userDropdown')?.classList.remove('open');
    }
});

async function logout() {
    try {
        await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' });
    } catch (e) {}
    location.href = '/login';
}

async function submitChangePassword(e) {
    e.preventDefault();
    const form = e.target;
    const data = Object.fromEntries(new FormData(form));
    try {
        await api('/api/auth/change-password', {
            method: 'POST',
            body: JSON.stringify(data),
        });
        toast('Password updated', 'success');
        hideModal('changePasswordModal');
        form.reset();
    } catch (err) {
        toast(`Error: ${err.message}`, 'error');
    }
}

// ── Workspace Management ──

async function loadWorkspaces() {
    try {
        // Workspaces endpoint doesn't need workspace ID header
        const res = await fetch(`${API}/api/workspaces`);
        allWorkspaces = await res.json();

        // Pick active workspace: saved -> default -> first
        const savedId = localStorage.getItem('active_workspace_id');
        let active = allWorkspaces.find(w => w.id === savedId);
        if (!active) active = allWorkspaces.find(w => w.is_default);
        if (!active && allWorkspaces.length) active = allWorkspaces[0];

        if (active) {
            setActiveWorkspace(active);
            renderWorkspaceList();
        }
    } catch (e) {
        console.error('Failed to load workspaces', e);
    }
}

function renderWorkspaceList() {
    const list = document.getElementById('workspaceList');
    list.innerHTML = allWorkspaces.map(w => `
        <div class="workspace-item ${w.id === activeWorkspace?.id ? 'active' : ''}" onclick="switchWorkspace('${w.id}')">
            <span class="workspace-color" style="background: ${w.color || '#4f8cff'}"></span>
            <span class="workspace-name">${w.name}</span>
            <svg class="check" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg>
        </div>
    `).join('');
}

function toggleWorkspaceDropdown() {
    document.getElementById('workspaceDropdown').classList.toggle('open');
}

document.addEventListener('click', (e) => {
    const switcher = document.getElementById('workspaceSwitcher');
    if (switcher && !switcher.contains(e.target)) {
        document.getElementById('workspaceDropdown')?.classList.remove('open');
    }
});

function switchWorkspace(id) {
    const ws = allWorkspaces.find(w => w.id === id);
    if (!ws) return;
    setActiveWorkspace(ws);
    renderWorkspaceList();
    document.getElementById('workspaceDropdown').classList.remove('open');
    toast(`Switched to ${ws.name}`, 'success');
    loadPageData(currentPage);
}

async function submitCreateWorkspace(e) {
    e.preventDefault();
    const form = e.target;
    const data = Object.fromEntries(new FormData(form));
    try {
        const res = await fetch(`${API}/api/workspaces`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        if (!res.ok) throw new Error((await res.json()).detail);
        const ws = await res.json();
        toast(`Workspace "${ws.name}" created`, 'success');
        hideModal('createWorkspaceModal');
        form.reset();
        await loadWorkspaces();
        // Auto-switch to the new workspace
        const newWs = allWorkspaces.find(w => w.id === ws.id);
        if (newWs) {
            setActiveWorkspace(newWs);
            renderWorkspaceList();
            loadPageData(currentPage);
        }
    } catch (err) {
        toast(`Error: ${err.message}`, 'error');
    }
}

async function loadManageWorkspaces() {
    const tbody = document.getElementById('workspacesManageTable');
    tbody.innerHTML = allWorkspaces.map(w => `
        <tr>
            <td><span class="workspace-color" style="background: ${w.color}; display: inline-block"></span></td>
            <td><strong>${w.name}</strong></td>
            <td><code style="font-size:11px">${w.slug}</code></td>
            <td>${w.timezone}</td>
            <td>${w.is_default ? '<span class="badge badge-active">Default</span>' : '-'}</td>
            <td><span class="badge ${w.is_active ? 'badge-active' : 'badge-paused'}">${w.is_active ? 'Active' : 'Inactive'}</span></td>
            <td>
                ${!w.is_default ? `<button class="btn btn-sm btn-danger" onclick="deleteWorkspace('${w.id}', '${w.name.replace(/'/g, "\\'")}')">Delete</button>` : '<span style="color: var(--text-muted); font-size:12px">Cannot delete</span>'}
            </td>
        </tr>
    `).join('');
}

async function deleteWorkspace(id, name) {
    if (!confirm(`Delete workspace "${name}"?\n\nThis will permanently delete all accounts, leads, campaigns, and email logs in this workspace. This cannot be undone.`)) return;
    try {
        const res = await fetch(`${API}/api/workspaces/${id}`, { method: 'DELETE' });
        if (!res.ok) throw new Error((await res.json()).detail);
        toast(`Workspace "${name}" deleted`, 'success');
        await loadWorkspaces();
        loadManageWorkspaces();
        loadPageData(currentPage);
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

function loadPageData(page) {
    switch (page) {
        case 'dashboard': loadDashboard(); break;
        case 'accounts': loadAccounts(); break;
        case 'leads': loadLeads(); break;
        case 'campaigns': loadCampaigns(); break;
        case 'analytics': loadAnalytics(); break;
        case 'email-logs': loadEmailLogs(); break;
        case 'suppressions': loadSuppressions(); break;
        case 'settings': loadSettings(); break;
        case 'inbox': loadInbox(); break;
        case 'campaign-detail': loadCampaignDetail(); break;
    }
}

// ── Inbox / Unibox ──

let inboxFilter = 'unread';
let inboxSelectedId = null;

async function refreshInboxBadge() {
    try {
        const stats = await api('/api/inbox/stats');
        const badge = document.getElementById('inboxBadge');
        if (stats.unread > 0) {
            badge.textContent = stats.unread;
            badge.style.display = 'inline-block';
        } else {
            badge.style.display = 'none';
        }
        document.getElementById('filterCountUnread').textContent = stats.unread;
        document.getElementById('filterCountAll').textContent = stats.total;
        document.getElementById('filterCountStarred').textContent = stats.starred;
    } catch (e) {}
}

async function loadInbox() {
    refreshInboxBadge();
    try {
        const replies = await api(`/api/inbox?status=${inboxFilter}&limit=100`);
        const list = document.getElementById('inboxList');
        if (!replies.length) {
            list.innerHTML = `<div class="empty-state" style="padding:40px;text-align:center">No ${inboxFilter} replies</div>`;
            document.getElementById('inboxDetail').innerHTML = `<div class="empty-state" style="padding:80px 40px;text-align:center"><div>No replies to show</div></div>`;
            return;
        }
        list.innerHTML = replies.map(r => `
            <div class="reply-item ${r.is_read ? '' : 'unread'} ${r.id === inboxSelectedId ? 'active' : ''}" onclick="openReply('${r.id}')">
                <div class="reply-from">
                    <span>${escapeHtml(r.from_name || r.from_email)}</span>
                    <span class="reply-time">${timeAgo(r.received_at)}${r.is_starred ? ' <span class="reply-star">★</span>' : ''}</span>
                </div>
                <div class="reply-subject">${escapeHtml(r.subject || '(no subject)')}</div>
                <div class="reply-snippet">${escapeHtml(r.snippet || '')}</div>
            </div>
        `).join('');
    } catch (e) {
        console.error('Inbox load error', e);
    }
}

function setInboxFilter(filter) {
    inboxFilter = filter;
    document.querySelectorAll('.inbox-filter-btn').forEach(b => {
        b.classList.toggle('active', b.dataset.filter === filter);
    });
    loadInbox();
}

async function openReply(replyId) {
    inboxSelectedId = replyId;
    // Highlight in list
    document.querySelectorAll('.reply-item').forEach(el => el.classList.remove('active'));

    try {
        const r = await api(`/api/inbox/${replyId}`);
        const detail = document.getElementById('inboxDetail');
        const bodyHtml = r.body_html || `<pre style="white-space:pre-wrap;font-family:inherit">${escapeHtml(r.body_text || '(no body)')}</pre>`;

        const leadCard = r.lead ? `
            <div class="reply-lead-card">
                <span><span class="label">Lead:</span><strong>${escapeHtml((r.lead.first_name || '') + ' ' + (r.lead.last_name || '')).trim() || r.from_email}</strong></span>
                ${r.lead.company ? `<span><span class="label">Company:</span><strong>${escapeHtml(r.lead.company)}</strong></span>` : ''}
                ${r.lead.title ? `<span><span class="label">Title:</span><strong>${escapeHtml(r.lead.title)}</strong></span>` : ''}
                <span><span class="label">Status:</span><span class="badge badge-${r.lead.status}">${r.lead.status}</span></span>
                <span><span class="label">Score:</span><strong>${r.lead.score || 0}</strong></span>
            </div>
        ` : '';

        const campaignTag = r.campaign ? `<span><span class="label">Campaign:</span><strong>${escapeHtml(r.campaign.name)}</strong></span>` : '';

        // AI classification badge
        const aiBadge = r.ai_classification ? `
            <span class="ai-badge ai-badge-${r.ai_classification}">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/></svg>
                AI: ${r.ai_classification.replace('_', ' ')}
            </span>
        ` : '';

        // Pre-fill AI draft if present and not yet sent
        const aiDraftBlock = (r.ai_draft_body_html && !r.ai_draft_sent) ? `
            <div class="ai-draft-banner">
                <div class="ai-draft-header">
                    <strong>✨ AI suggested reply</strong>
                    <span style="font-size:11px;color:var(--text-muted)">Edit before sending or click Use Draft</span>
                </div>
                <div class="ai-draft-actions">
                    <button class="btn btn-sm btn-primary" onclick="useAiDraft('${r.id}')">Use Draft</button>
                    <button class="btn btn-sm btn-outline" onclick="regenerateAiDraft('${r.id}')">Regenerate</button>
                </div>
            </div>
        ` : '';

        const aiSentNote = r.ai_draft_sent ? `<div class="ai-draft-sent">✓ AI auto-replied to this (e.g. unsubscribe handled)</div>` : '';

        detail.innerHTML = `
            <div class="reply-detail-header">
                <div class="reply-detail-actions">
                    <button class="icon-btn ${r.is_starred ? 'starred' : ''}" onclick="toggleStar('${r.id}', ${!r.is_starred})">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="${r.is_starred ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
                        ${r.is_starred ? 'Starred' : 'Star'}
                    </button>
                    <button class="icon-btn" onclick="markUnread('${r.id}', ${r.is_read})">
                        ${r.is_read ? 'Mark unread' : 'Mark read'}
                    </button>
                    <button class="icon-btn" onclick="archiveReply('${r.id}', ${!r.is_archived})">
                        ${r.is_archived ? 'Unarchive' : 'Archive'}
                    </button>
                    ${r.lead ? `<button class="icon-btn" onclick="updateLeadStatus('${r.lead.id}', 'interested')">Mark interested</button>` : ''}
                    ${r.lead ? `<button class="icon-btn" onclick="updateLeadStatus('${r.lead.id}', 'not_interested')">Not interested</button>` : ''}
                </div>
                <div class="reply-detail-subject">${escapeHtml(r.subject || '(no subject)')}</div>
                <div class="reply-detail-meta">
                    <span><span class="label">From:</span><strong>${escapeHtml(r.from_name || r.from_email)}</strong> &lt;${escapeHtml(r.from_email)}&gt;</span>
                    <span><span class="label">To:</span>${escapeHtml(r.to_email || '')}</span>
                    <span><span class="label">Received:</span>${timeAgo(r.received_at)}</span>
                    ${campaignTag}
                    ${aiBadge}
                </div>
                ${leadCard}
                ${aiSentNote}
            </div>
            <div class="reply-detail-body">
                <iframe id="replyBodyFrame" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox"></iframe>
            </div>
            <div class="reply-compose">
                ${aiDraftBlock}
                <form onsubmit="sendReply(event, '${r.id}')">
                    <textarea name="body" id="replyBody-${r.id}" placeholder="Type your reply..." required></textarea>
                    <div class="reply-compose-actions">
                        <span class="reply-compose-info">Replying from <strong>${escapeHtml(r.to_email || '')}</strong> · subject: <strong>Re: ${escapeHtml(r.subject || '')}</strong></span>
                        <button type="submit" class="btn btn-primary">Send Reply</button>
                    </div>
                </form>
            </div>
        `;

        // Render HTML body in sandbox iframe to prevent style/script bleed
        const iframe = document.getElementById('replyBodyFrame');
        const doc = iframe.contentDocument || iframe.contentWindow.document;
        doc.open();
        doc.write(`<!doctype html><html><head><base target="_blank"><style>body{font-family:Arial,sans-serif;font-size:14px;line-height:1.6;color:#222;padding:12px;margin:0}img{max-width:100%}a{color:#1a73e8}</style></head><body>${bodyHtml}</body></html>`);
        doc.close();
        // Auto-resize iframe to content
        setTimeout(() => {
            try {
                iframe.style.height = (doc.body.scrollHeight + 30) + 'px';
            } catch (e) {}
        }, 100);

        // Auto-mark-read
        if (!r.is_read) {
            api(`/api/inbox/${replyId}/mark-read?is_read=true`, { method: 'POST' }).then(refreshInboxBadge);
        }

        // Highlight in list
        const itemEl = document.querySelector(`.reply-item[onclick*="${replyId}"]`);
        if (itemEl) {
            itemEl.classList.add('active');
            itemEl.classList.remove('unread');
        }
    } catch (e) {
        toast(`Error loading reply: ${e.message}`, 'error');
    }
}

async function toggleStar(id, starred) {
    try {
        await api(`/api/inbox/${id}/star?starred=${starred}`, { method: 'POST' });
        openReply(id);
        refreshInboxBadge();
    } catch (e) { toast(e.message, 'error'); }
}

async function markUnread(id, currentlyRead) {
    try {
        await api(`/api/inbox/${id}/mark-read?is_read=${!currentlyRead}`, { method: 'POST' });
        refreshInboxBadge();
        loadInbox();
    } catch (e) { toast(e.message, 'error'); }
}

async function archiveReply(id, archived) {
    try {
        await api(`/api/inbox/${id}/archive?archived=${archived}`, { method: 'POST' });
        toast(archived ? 'Archived' : 'Unarchived', 'success');
        refreshInboxBadge();
        loadInbox();
    } catch (e) { toast(e.message, 'error'); }
}

async function updateLeadStatus(leadId, status) {
    try {
        await api(`/api/leads/${leadId}`, { method: 'PATCH', body: JSON.stringify({ status }) });
        toast(`Lead marked ${status.replace('_', ' ')}`, 'success');
    } catch (e) { toast(e.message, 'error'); }
}

async function useAiDraft(replyId) {
    try {
        const r = await api(`/api/inbox/${replyId}`);
        if (!r.ai_draft_body_html) {
            toast('No AI draft available', 'error');
            return;
        }
        // Strip HTML to plain text for the textarea
        const tmp = document.createElement('div');
        tmp.innerHTML = r.ai_draft_body_html;
        const textarea = document.getElementById(`replyBody-${replyId}`);
        if (textarea) {
            textarea.value = tmp.textContent.trim();
            textarea.focus();
            textarea.scrollTop = textarea.scrollHeight;
        }
        toast('AI draft loaded — edit and send', 'success');
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

async function regenerateAiDraft(replyId) {
    toast('Regenerating with AI...', 'info');
    try {
        await api(`/api/inbox/${replyId}/regenerate-draft`, { method: 'POST' });
        openReply(replyId);  // reload the view
        toast('New draft ready', 'success');
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

async function sendReply(e, replyId) {
    e.preventDefault();
    const form = e.target;
    const text = form.body.value.trim();
    if (!text) return;
    const html = '<p>' + text.replace(/\n\n+/g, '</p><p>').replace(/\n/g, '<br>') + '</p>';
    try {
        await api(`/api/inbox/${replyId}/reply`, {
            method: 'POST',
            body: JSON.stringify({ body_html: html, body_text: text }),
        });
        toast('Reply sent', 'success');
        form.reset();
    } catch (err) {
        toast(`Send failed: ${err.message}`, 'error');
    }
}

function escapeHtml(s) {
    if (s == null) return '';
    return String(s).replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
}

async function loadSettings() {
    if (!activeWorkspace) return;
    try {
        const ws = await api(`/api/workspaces/${activeWorkspace.id}`);
        const form = document.getElementById('settingsForm');
        form.name.value = ws.name || '';
        form.color.value = ws.color || '#4f8cff';
        form.company_name.value = ws.company_name || '';
        form.company_address.value = ws.company_address || '';
        form.unsubscribe_footer_html.value = ws.unsubscribe_footer_html || '';
        form.tracking_domain.value = ws.tracking_domain || '';
        form.domain_send_limit_per_hour.value = ws.domain_send_limit_per_hour || 20;
        if (form.webhook_url) form.webhook_url.value = ws.webhook_url || '';
        if (form.webhook_secret) form.webhook_secret.value = ws.webhook_secret || '';
        if (form.calendar_link) form.calendar_link.value = ws.calendar_link || '';
        if (form.enable_open_tracking) form.enable_open_tracking.checked = ws.enable_open_tracking !== false;
        if (form.enable_click_tracking) form.enable_click_tracking.checked = ws.enable_click_tracking !== false;
        if (form.plain_text_only) form.plain_text_only.checked = ws.plain_text_only === true;
    } catch (e) {
        toast(`Error loading settings: ${e.message}`, 'error');
    }
}

async function submitSettings(e) {
    e.preventDefault();
    const form = e.target;
    const data = Object.fromEntries(new FormData(form));
    if (data.domain_send_limit_per_hour) {
        data.domain_send_limit_per_hour = parseInt(data.domain_send_limit_per_hour);
    }
    // Checkboxes: present in FormData only when checked
    data.enable_open_tracking = form.enable_open_tracking?.checked ?? true;
    data.enable_click_tracking = form.enable_click_tracking?.checked ?? true;
    data.plain_text_only = form.plain_text_only?.checked ?? false;
    try {
        await fetch(`${API}/api/workspaces/${activeWorkspace.id}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        toast('Settings saved', 'success');
        await loadWorkspaces();
        renderWorkspaceList();
    } catch (err) {
        toast(`Error: ${err.message}`, 'error');
    }
}

function refreshData() {
    loadPageData(currentPage);
    toast('Data refreshed', 'info');
}

// ── Dashboard ──

async function loadDashboard() {
    try {
        const data = await api('/api/analytics/overview');

        // Stats cards
        document.getElementById('statSentToday').textContent = num(data.today?.total_sent_today || 0);
        document.getElementById('statOpened').textContent = num(data.emails?.opened || 0);
        document.getElementById('statClicked').textContent = num(data.emails?.clicked || 0);
        document.getElementById('statReplied').textContent = num(data.emails?.replied || 0);

        // Capacity badge
        document.getElementById('capacitySent').textContent = num(data.today?.total_sent_today || 0);
        document.getElementById('capacityTotal').textContent = num(data.today?.total_capacity || 10000);

        // Progress bar
        const sent = data.today?.total_sent_today || 0;
        const capacity = data.today?.total_capacity || 10000;
        const pct = capacity > 0 ? (sent / capacity * 100) : 0;
        document.getElementById('sendingProgress').style.width = `${pct}%`;
        document.getElementById('progressSent').textContent = `${num(sent)} sent`;
        document.getElementById('progressRemaining').textContent = `${num(data.today?.remaining || capacity)} remaining`;

        // Accounts mini grid
        const miniGrid = document.getElementById('accountsMiniGrid');
        if (data.today?.per_account) {
            miniGrid.innerHTML = data.today.per_account.map(a => `
                <div class="account-mini">
                    <div class="email">${a.email.split('@')[0]}</div>
                    <div class="count">${a.sent_today}</div>
                    <div class="limit">/ ${a.daily_limit}</div>
                </div>
            `).join('');
        }

        // Pipeline bars
        const pipeline = data.leads?.by_status || {};
        const totalLeads = data.leads?.total || 1;
        const pipelineColors = {
            new: 'var(--blue)', contacted: 'var(--purple)', replied: 'var(--orange)',
            interested: 'var(--green)', not_interested: 'var(--text-muted)',
            bounced: 'var(--red)', unsubscribed: 'var(--red)',
        };
        document.getElementById('pipelineBars').innerHTML = Object.entries(pipeline)
            .sort((a, b) => b[1] - a[1])
            .map(([status, count]) => `
                <div class="pipeline-row">
                    <span class="pipeline-label">${status.replace('_', ' ')}</span>
                    <div class="pipeline-bar-container">
                        <div class="pipeline-bar-fill" style="width: ${count / totalLeads * 100}%; background: ${pipelineColors[status] || 'var(--blue)'}"></div>
                    </div>
                    <span class="pipeline-count">${num(count)}</span>
                </div>
            `).join('') || '<div class="empty-state">No leads yet</div>';

        // Engagement rates
        const emails = data.emails || {};
        document.getElementById('rateItems').innerHTML = `
            <div class="rate-item">
                <div class="rate-circle blue">${emails.open_rate || 0}%</div>
                <div class="rate-info">
                    <span class="rate-label">Open Rate</span>
                    <span class="rate-sublabel">${num(emails.opened || 0)} of ${num(emails.total_sent || 0)} emails</span>
                </div>
            </div>
            <div class="rate-item">
                <div class="rate-circle green">${emails.click_rate || 0}%</div>
                <div class="rate-info">
                    <span class="rate-label">Click Rate</span>
                    <span class="rate-sublabel">${num(emails.clicked || 0)} clicks</span>
                </div>
            </div>
            <div class="rate-item">
                <div class="rate-circle purple">${emails.reply_rate || 0}%</div>
                <div class="rate-info">
                    <span class="rate-label">Reply Rate</span>
                    <span class="rate-sublabel">${num(emails.replied || 0)} replies</span>
                </div>
            </div>
        `;

        // Recent activity
        loadRecentActivity();

    } catch (e) {
        console.error('Dashboard load error', e);
    }
}

async function loadRecentActivity() {
    try {
        const logs = await api('/api/analytics/email-logs?limit=20');
        const list = document.getElementById('activityList');

        if (!logs.length) {
            list.innerHTML = '<div class="empty-state">No activity yet. Start a campaign to see activity here.</div>';
            return;
        }

        list.innerHTML = logs.map(l => {
            let type = l.status;
            let text = `Email <strong>${l.status}</strong> to ${l.to}`;
            if (l.replied) { type = 'replied'; text = `<strong>Reply</strong> from ${l.to}`; }
            else if (l.clicked) { type = 'clicked'; text = `<strong>Click</strong> by ${l.to}`; }
            else if (l.opened) { type = 'opened'; text = `<strong>Opened</strong> by ${l.to}`; }

            return `
                <div class="activity-item">
                    <div class="activity-dot ${type}"></div>
                    <div class="activity-text">${text}</div>
                    <div class="activity-time">${timeAgo(l.sent_at)}</div>
                </div>
            `;
        }).join('');
    } catch (e) {}
}

// ── Accounts ──

async function loadAccounts() {
    try {
        const accounts = await api('/api/accounts');
        const tbody = document.getElementById('accountsTable');

        if (!accounts.length) {
            tbody.innerHTML = '<tr><td colspan="8" class="empty-state">No accounts configured. Add your first email account.</td></tr>';
            return;
        }

        tbody.innerHTML = accounts.map(a => {
            const role = a.is_warmup_recipient ? 'Warmup recipient' : 'Sender';
            const roleClass = a.is_warmup_recipient ? 'badge-purple' : 'badge-active';
            let warmupCell = '—';
            if (a.warmup_started_at) {
                const days = Math.floor((Date.now() - new Date(a.warmup_started_at).getTime()) / 86400000);
                warmupCell = `Day ${days + 1} <span style="color:var(--text-muted);font-size:11px">· score ${Math.round(a.warmup_score || 0)}%</span>`;
            }
            return `
                <tr>
                    <td><strong>${a.email}</strong></td>
                    <td><span class="badge" style="background:${a.is_warmup_recipient ? 'var(--purple-bg)' : 'var(--blue-bg)'};color:${a.is_warmup_recipient ? 'var(--purple)' : 'var(--blue)'}">${role}</span></td>
                    <td>${a.provider}</td>
                    <td><span class="badge ${a.is_active ? 'badge-active' : 'badge-paused'}">${a.is_active ? 'Active' : 'Inactive'}</span></td>
                    <td>${warmupCell}</td>
                    <td>${a.is_warmup_recipient ? '—' : a.sent_today}</td>
                    <td>${a.is_warmup_recipient ? '—' : a.daily_limit}</td>
                    <td>
                        <button class="btn btn-sm btn-outline" onclick="toggleAccount('${a.id}', ${!a.is_active})">
                            ${a.is_active ? 'Disable' : 'Enable'}
                        </button>
                    </td>
                </tr>
            `;
        }).join('');
    } catch (e) {
        console.error('Accounts load error', e);
    }
}

async function toggleAccount(id, active) {
    try {
        await api(`/api/accounts/${id}`, {
            method: 'PATCH',
            body: JSON.stringify({ is_active: active }),
        });
        toast(`Account ${active ? 'enabled' : 'disabled'}`, 'success');
        loadAccounts();
    } catch (e) {
        toast('Failed to update account', 'error');
    }
}

async function submitAddAccount(e) {
    e.preventDefault();
    const form = e.target;
    const data = Object.fromEntries(new FormData(form));
    data.smtp_port = parseInt(data.smtp_port);
    data.imap_port = parseInt(data.imap_port);
    data.daily_limit = parseInt(data.daily_limit);
    data.hourly_limit = 50;
    data.is_warmup_recipient = form.is_warmup_recipient?.checked ?? false;

    try {
        await api('/api/accounts', { method: 'POST', body: JSON.stringify(data) });
        toast('Account added successfully', 'success');
        hideModal('addAccountModal');
        form.reset();
        loadAccounts();
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

function updateSmtpDefaults(select) {
    const form = select.closest('form');
    const defaults = {
        google: { smtp_host: 'smtp.gmail.com', smtp_port: 587, imap_host: 'imap.gmail.com' },
        microsoft: { smtp_host: 'smtp.office365.com', smtp_port: 587, imap_host: 'outlook.office365.com' },
        other: { smtp_host: '', smtp_port: 587, imap_host: '' },
    };
    const d = defaults[select.value];
    form.querySelector('[name="smtp_host"]').value = d.smtp_host;
    form.querySelector('[name="smtp_port"]').value = d.smtp_port;
    form.querySelector('[name="imap_host"]').value = d.imap_host;
}

// ── Leads ──

async function loadLeads() {
    try {
        const status = document.getElementById('leadStatusFilter').value;
        const params = new URLSearchParams({ limit: LEADS_PER_PAGE, offset: leadsCurrentPage * LEADS_PER_PAGE });
        if (status) params.set('status', status);

        const [leads, countData] = await Promise.all([
            api(`/api/leads?${params}`),
            api(`/api/leads/count${status ? '?status=' + status : ''}`),
        ]);

        document.getElementById('leadsCount').textContent = `${num(countData.count)} leads${status ? ` (${status})` : ''}`;

        const tbody = document.getElementById('leadsTable');
        if (!leads.length) {
            tbody.innerHTML = '<tr><td colspan="7" class="empty-state">No leads found. Import a CSV to get started.</td></tr>';
            return;
        }

        tbody.innerHTML = leads.map(l => `
            <tr>
                <td><strong>${l.email}</strong></td>
                <td>${[l.first_name, l.last_name].filter(Boolean).join(' ') || '-'}</td>
                <td>${l.company || '-'}</td>
                <td>${l.title || '-'}</td>
                <td><span class="badge badge-${l.status}">${l.status}</span></td>
                <td>${l.score || 0}</td>
                <td>${(l.tags || []).map(t => `<span class="tag">${t}</span>`).join('') || '-'}</td>
            </tr>
        `).join('');

        // Pagination
        const totalPages = Math.ceil(countData.count / LEADS_PER_PAGE);
        document.getElementById('leadsPageInfo').textContent = `Page ${leadsCurrentPage + 1} of ${totalPages || 1}`;
        document.getElementById('leadsPrev').disabled = leadsCurrentPage === 0;
        document.getElementById('leadsNext').disabled = leadsCurrentPage >= totalPages - 1;

    } catch (e) {
        console.error('Leads load error', e);
    }
}

function leadsPage(delta) {
    leadsCurrentPage = Math.max(0, leadsCurrentPage + delta);
    loadLeads();
}

async function submitImportLeads(e) {
    e.preventDefault();
    const form = e.target;
    const formData = new FormData(form);

    try {
        const res = await fetch('/api/leads/import', { method: 'POST', body: formData });
        const data = await res.json();

        if (!res.ok) throw new Error(data.detail || 'Import failed');

        toast(`Imported ${data.imported} leads (${data.duplicates} dupes, ${data.suppressed} suppressed)`, 'success');
        hideModal('importLeadsModal');
        form.reset();
        loadLeads();
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

async function scoreAllLeads() {
    try {
        const data = await api('/api/leads/score-all', { method: 'POST' });
        toast(`Scored ${data.scored} leads`, 'success');
        loadLeads();
    } catch (e) {
        toast('Scoring failed', 'error');
    }
}

// ── Campaigns ──

async function loadCampaigns() {
    try {
        const campaigns = await api('/api/campaigns');
        const grid = document.getElementById('campaignsGrid');

        if (!campaigns.length) {
            grid.innerHTML = '<div class="empty-state" style="grid-column: 1/-1; padding: 60px;">No campaigns yet. Create your first campaign to start sending.</div>';
            return;
        }

        const detailed = await Promise.all(
            campaigns.map(c => api(`/api/campaigns/${c.id}`).catch(() => c))
        );

        grid.innerHTML = detailed.map((c, i) => {
            const id = campaigns[i].id;  // canonical id
            return `
            <div class="campaign-card">
                <div class="campaign-card-header">
                    <h3 style="cursor:pointer; color:var(--text-primary)" onclick="openCampaignDetail('${id}')">${escapeHtml(c.campaign || c.name)}</h3>
                    <span class="badge badge-${c.status}">${c.status}</span>
                </div>
                <div class="campaign-stats">
                    <div class="campaign-stat"><span class="campaign-stat-value" style="color: var(--blue)">${num(c.total_sent || 0)}</span><span class="campaign-stat-label">Sent</span></div>
                    <div class="campaign-stat"><span class="campaign-stat-value" style="color: var(--green)">${c.open_rate || 0}%</span><span class="campaign-stat-label">Opens</span></div>
                    <div class="campaign-stat"><span class="campaign-stat-value" style="color: var(--purple)">${c.click_rate || 0}%</span><span class="campaign-stat-label">Clicks</span></div>
                    <div class="campaign-stat"><span class="campaign-stat-value" style="color: var(--orange)">${c.reply_rate || 0}%</span><span class="campaign-stat-label">Replies</span></div>
                </div>
                ${c.steps ? `<div style="font-size: 12px; color: var(--text-muted); margin-bottom: 12px;">${c.steps.length} step${c.steps.length !== 1 ? 's' : ''} in sequence</div>` : ''}
                <div class="campaign-actions">
                    <button class="btn btn-sm btn-outline" onclick="openCampaignDetail('${id}')">View</button>
                    ${c.status === 'draft' ? `<button class="btn btn-sm btn-success" onclick="campaignAction('${id}', 'activate')">Activate</button>` : ''}
                    ${c.status === 'active' ? `<button class="btn btn-sm btn-outline" onclick="campaignAction('${id}', 'pause')">Pause</button>` : ''}
                    ${c.status === 'paused' ? `<button class="btn btn-sm btn-success" onclick="campaignAction('${id}', 'activate')">Resume</button>` : ''}
                    ${c.status === 'active' ? `<button class="btn btn-sm btn-primary" onclick="runCampaign('${id}')">Run Now</button>` : ''}
                </div>
            </div>
        `;}).join('');
    } catch (e) {
        console.error('Campaigns load error', e);
    }
}

// ── Campaign Detail Page ──

let currentCampaignId = null;

async function openCampaignDetail(id) {
    currentCampaignId = id;
    navigateTo('campaign-detail');
}

async function loadCampaignDetail() {
    const content = document.getElementById('campaignDetailContent');
    if (!currentCampaignId) {
        content.innerHTML = '<div class="empty-state" style="padding:60px;text-align:center">No campaign selected. Go back and click View.</div>';
        return;
    }
    content.innerHTML = '<div class="empty-state" style="padding:60px;text-align:center">Loading...</div>';
    let c, leadsData;
    try {
        [c, leadsData] = await Promise.all([
            api(`/api/campaigns/${currentCampaignId}/full`),
            api(`/api/campaigns/${currentCampaignId}/target-leads?limit=20`),
        ]);
    } catch (e) {
        content.innerHTML = `<div class="empty-state" style="padding:60px;text-align:center;color:var(--red)">
            <div style="font-size:14px;margin-bottom:8px;font-weight:600">Failed to load campaign</div>
            <div style="font-size:13px;color:var(--text-secondary)">${escapeHtml(e.message || String(e))}</div>
            <div style="font-size:12px;color:var(--text-muted);margin-top:14px">Campaign ID: <code>${escapeHtml(currentCampaignId)}</code></div>
        </div>`;
        return;
    }
    try {

        const dayNames = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
        const sendDays = (c.sending_days || []).map(d => dayNames[d]).join(', ') || '—';
        const tags = (c.target_tags || []).map(t => `<span class="tag">${escapeHtml(t)}</span>`).join(' ') || '<span style="color:var(--text-muted)">none (all leads)</span>';

        const actionBtns = `
            ${c.status === 'draft' ? `<button class="btn btn-success" onclick="campaignAction('${c.id}', 'activate'); setTimeout(loadCampaignDetail, 400)">Activate</button>` : ''}
            ${c.status === 'active' ? `<button class="btn btn-outline" onclick="campaignAction('${c.id}', 'pause'); setTimeout(loadCampaignDetail, 400)">Pause</button>` : ''}
            ${c.status === 'paused' ? `<button class="btn btn-success" onclick="campaignAction('${c.id}', 'activate'); setTimeout(loadCampaignDetail, 400)">Resume</button>` : ''}
            ${c.status === 'active' ? `<button class="btn btn-primary" onclick="runCampaign('${c.id}')">Run Now</button>` : ''}
            <button class="btn btn-outline btn-sm" onclick="duplicateCampaignFromDetail('${c.id}')">Duplicate</button>
        `;

        const stepsHtml = c.steps.map(step => {
            // Strip HTML for preview
            const preview = (step.body_html || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 350);
            return `
                <div class="cd-step">
                    <div class="cd-step-header">
                        <div class="cd-step-meta">
                            <span class="cd-step-badge">Step ${step.step_order}</span>
                            ${step.delay_days ? `<span class="cd-step-condition">+${step.delay_days}d delay</span>` : '<span class="cd-step-condition">immediate</span>'}
                            <span class="cd-step-condition">if: ${step.send_if}</span>
                        </div>
                        <div class="cd-step-actions">
                            <button class="btn btn-sm btn-outline" onclick="previewStep('${c.id}', '${step.id}')">Preview</button>
                            <button class="btn btn-sm btn-outline" onclick="openEditStep('${c.id}', '${step.id}')">Edit</button>
                            ${c.steps.length > 1 ? `<button class="btn btn-sm btn-outline" onclick="deleteStep('${c.id}', '${step.id}', ${step.step_order})">Delete</button>` : ''}
                        </div>
                    </div>
                    <div class="cd-step-subject">📧 ${escapeHtml(step.subject || '(no subject)')}</div>
                    <div class="cd-step-body-preview">${escapeHtml(preview)}${preview.length >= 350 ? '...' : ''}</div>
                    <div class="cd-step-stats">
                        <span><strong>${num(step.stats.sent)}</strong> sent</span>
                        <span><strong>${step.stats.open_rate}%</strong> opens (${step.stats.opened})</span>
                        <span><strong>${step.stats.reply_rate}%</strong> replies (${step.stats.replied})</span>
                        <span>clicks: <strong>${step.stats.clicked}</strong></span>
                    </div>
                </div>
            `;
        }).join('');

        const leadsHtml = leadsData.leads.length ? `
            <table class="data-table">
                <thead><tr><th>Email</th><th>Name</th><th>Company</th><th>Title</th><th>Status</th><th>Score</th></tr></thead>
                <tbody>
                    ${leadsData.leads.map(l => `
                        <tr>
                            <td><strong>${escapeHtml(l.email)}</strong></td>
                            <td>${escapeHtml([l.first_name, l.last_name].filter(Boolean).join(' ') || '-')}</td>
                            <td>${escapeHtml(l.company || '-')}</td>
                            <td>${escapeHtml(l.title || '-')}</td>
                            <td><span class="badge badge-${l.status}">${l.status}</span></td>
                            <td>${l.score || 0}</td>
                        </tr>
                    `).join('')}
                </tbody>
            </table>
        ` : '<div class="cd-leads-empty">No matching leads (none with these tags + statuses)</div>';

        content.innerHTML = `
            <div class="cd-top">
                <div class="cd-top-row">
                    <div style="flex:1; min-width:0">
                        <div class="cd-name">${escapeHtml(c.name)}</div>
                        ${c.description ? `<div class="cd-desc">${escapeHtml(c.description)}</div>` : ''}
                    </div>
                    <div style="display:flex; align-items:center; gap:10px; flex-shrink:0">
                        <span class="badge badge-${c.status}" style="font-size:13px; padding:4px 12px">${c.status}</span>
                        ${actionBtns}
                    </div>
                </div>
                <div class="cd-meta">
                    <span><span style="color:var(--text-muted)">Type:</span> <strong>${c.campaign_type}</strong></span>
                    <span><span style="color:var(--text-muted)">Timezone:</span> <strong>${c.timezone}</strong></span>
                    <span><span style="color:var(--text-muted)">Window:</span> <strong>${c.sending_window_start} – ${c.sending_window_end}</strong></span>
                    <span><span style="color:var(--text-muted)">Days:</span> <strong>${sendDays}</strong></span>
                    <span><span style="color:var(--text-muted)">Tags:</span> ${tags}</span>
                    <span><span style="color:var(--text-muted)">Created:</span> ${timeAgo(c.created_at)}</span>
                </div>
            </div>

            <div class="cd-stats-grid">
                <div class="cd-stat"><span class="cd-stat-value" style="color: var(--blue)">${num(c.stats.total_sent)}</span><span class="cd-stat-label">Sent</span></div>
                <div class="cd-stat"><span class="cd-stat-value" style="color: var(--green)">${c.stats.open_rate}%</span><span class="cd-stat-label">Open Rate</span></div>
                <div class="cd-stat"><span class="cd-stat-value" style="color: var(--purple)">${c.stats.click_rate}%</span><span class="cd-stat-label">Click Rate</span></div>
                <div class="cd-stat"><span class="cd-stat-value" style="color: var(--orange)">${c.stats.reply_rate}%</span><span class="cd-stat-label">Reply Rate</span></div>
                <div class="cd-stat"><span class="cd-stat-value" style="color: var(--red)">${c.stats.bounced}</span><span class="cd-stat-label">Bounced</span></div>
                <div class="cd-stat"><span class="cd-stat-value" style="color: var(--text-muted)">${c.stats.failed}</span><span class="cd-stat-label">Failed</span></div>
            </div>

            <div class="cd-section">
                <div class="cd-section-header">
                    <h3>Email Sequence (${c.steps.length} step${c.steps.length !== 1 ? 's' : ''})</h3>
                </div>
                <div class="cd-section-body">${stepsHtml}</div>
            </div>

            <div class="cd-section">
                <div class="cd-section-header">
                    <h3>Target Leads</h3>
                    <span style="font-size:12px; color:var(--text-secondary)"><strong>${num(leadsData.total)}</strong> matching leads (showing ${leadsData.leads.length})</span>
                </div>
                <div class="cd-section-body" style="padding:0">
                    ${leadsHtml}
                </div>
            </div>
        `;
    } catch (renderErr) {
        console.error('Render error:', renderErr);
        content.innerHTML = `<div class="empty-state" style="padding:60px;text-align:center;color:var(--red)">
            <div style="font-size:14px;margin-bottom:8px;font-weight:600">Render error</div>
            <div style="font-size:13px;color:var(--text-secondary);font-family:monospace;text-align:left;max-width:600px;margin:8px auto;background:var(--bg-hover);padding:10px;border-radius:6px">${escapeHtml(renderErr.message || String(renderErr))}\n${escapeHtml((renderErr.stack || '').split('\n').slice(0, 4).join('\n'))}</div>
        </div>`;
    }
}

async function openEditStep(campaignId, stepId) {
    try {
        const c = await api(`/api/campaigns/${campaignId}/full`);
        const step = c.steps.find(s => s.id === stepId);
        if (!step) return;
        const form = document.getElementById('editStepForm');
        form.campaign_id.value = campaignId;
        form.step_id.value = stepId;
        form.subject.value = step.subject || '';
        form.body_html.value = step.body_html || '';
        form.delay_days.value = step.delay_days || 0;
        form.send_if.value = step.send_if || 'always';
        document.getElementById('editStepTitle').textContent = `Edit Step ${step.step_order}`;
        showModal('editStepModal');
    } catch (e) {
        toast(e.message, 'error');
    }
}

async function submitEditStep(e) {
    e.preventDefault();
    const form = e.target;
    const data = Object.fromEntries(new FormData(form));
    const cid = data.campaign_id;
    const sid = data.step_id;
    const body = {
        subject: data.subject,
        body_html: data.body_html,
        delay_days: parseInt(data.delay_days),
        send_if: data.send_if,
    };
    try {
        await api(`/api/campaigns/${cid}/steps/${sid}`, {
            method: 'PATCH',
            body: JSON.stringify(body),
        });
        toast('Step updated', 'success');
        hideModal('editStepModal');
        loadCampaignDetail();
    } catch (err) {
        toast(`Error: ${err.message}`, 'error');
    }
}

async function deleteStep(campaignId, stepId, stepOrder) {
    if (!confirm(`Delete step ${stepOrder}? This cannot be undone.`)) return;
    try {
        await api(`/api/campaigns/${campaignId}/steps/${stepId}`, { method: 'DELETE' });
        toast(`Step ${stepOrder} deleted`, 'success');
        loadCampaignDetail();
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

// ── Email Preview ──

let previewState = { subject: '', body_html: '', body_text: '', stepLabel: '' };

async function previewStep(campaignId, stepId) {
    try {
        const c = await api(`/api/campaigns/${campaignId}/full`);
        const step = c.steps.find(s => s.id === stepId);
        if (!step) return;
        previewState = {
            subject: step.subject || '',
            body_html: step.body_html || '',
            body_text: step.body_text || '',
            stepLabel: `${escapeHtml(c.name)} — Step ${step.step_order}`,
        };
        await openPreview();
    } catch (e) {
        toast(`Preview error: ${e.message}`, 'error');
    }
}

async function previewFromEditModal() {
    const form = document.getElementById('editStepForm');
    previewState = {
        subject: form.subject.value,
        body_html: form.body_html.value,
        body_text: '',
        stepLabel: 'Live preview (unsaved edits)',
    };
    await openPreview();
}

async function openPreview() {
    document.getElementById('previewModalTitle').textContent = 'Email Preview · ' + previewState.stepLabel;

    // Load lead options if not already populated
    const sel = document.getElementById('previewLeadSelect');
    if (sel.options.length <= 1) {
        try {
            const leads = await api('/api/leads?limit=20');
            for (const l of leads) {
                const opt = document.createElement('option');
                opt.value = l.id;
                opt.textContent = `${l.first_name || ''} ${l.last_name || ''}`.trim() + ` · ${l.company || l.email}`;
                sel.appendChild(opt);
            }
        } catch (e) {}
    }

    showModal('previewEmailModal');
    refreshPreview();
}

async function refreshPreview() {
    const leadId = document.getElementById('previewLeadSelect').value;
    const body = {
        subject: previewState.subject,
        body_html: previewState.body_html,
        body_text: previewState.body_text || null,
    };
    if (leadId) body.lead_id = leadId;

    try {
        const result = await api('/api/preview', {
            method: 'POST',
            body: JSON.stringify(body),
        });

        document.getElementById('previewSubject').textContent = result.subject || '';
        document.getElementById('previewFrom').textContent = result.from || '';
        document.getElementById('previewTo').textContent = result.to || (leadId ? '(selected lead)' : 'jane@acme.com');

        // Headers
        const hdrs = result.headers || {};
        document.getElementById('previewHeaders').textContent =
            `List-Unsubscribe: ${hdrs['List-Unsubscribe'] || '(none)'}`;

        // Warnings
        const warningsEl = document.getElementById('previewWarnings');
        const warnings = result.warnings || [];
        if (warnings.length) {
            warningsEl.innerHTML = warnings.map(w => `<div class="preview-warning">${escapeHtml(w)}</div>`).join('');
        } else {
            warningsEl.innerHTML = '<div class="preview-warnings-empty">✓ No deliverability warnings</div>';
        }

        // Body in sandboxed iframe
        const iframe = document.getElementById('previewBody');
        const doc = iframe.contentDocument || iframe.contentWindow.document;
        doc.open();
        doc.write(`<!doctype html><html><head><base target="_blank"><style>body{font-family:Arial,sans-serif;font-size:14px;line-height:1.6;color:#222;padding:18px;margin:0;background:white}img{max-width:100%}a{color:#1a73e8}</style></head><body>${result.body_html || ''}</body></html>`);
        doc.close();
        setTimeout(() => {
            try {
                const h = doc.body.scrollHeight + 30;
                iframe.style.height = Math.max(h, 380) + 'px';
            } catch (e) {}
        }, 80);
    } catch (e) {
        toast(`Preview error: ${e.message}`, 'error');
    }
}

async function duplicateCampaignFromDetail(campaignId) {
    const newName = prompt('Name for the duplicate:', '');
    try {
        const params = newName ? `?new_name=${encodeURIComponent(newName)}` : '';
        const res = await api(`/api/campaigns/${campaignId}/duplicate${params}`, { method: 'POST' });
        toast('Campaign duplicated', 'success');
        currentCampaignId = res.id;
        loadCampaignDetail();
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

async function campaignAction(id, action) {
    try {
        await api(`/api/campaigns/${id}/${action}`, { method: 'POST' });
        toast(`Campaign ${action}d`, 'success');
        loadCampaigns();
    } catch (e) {
        toast(`Failed: ${e.message}`, 'error');
    }
}

async function runCampaign(id, force = false) {
    toast('Running campaign...', 'info');
    try {
        const url = `/api/campaigns/${id}/run${force ? '?force=true' : ''}`;
        const data = await api(url, { method: 'POST' });
        const results = data.results || [];
        const totalSent = results.reduce((s, r) => s + (r.sent || 0), 0);
        const skipped = results.find(r => r.skipped);
        if (skipped && !force) {
            const ok = confirm(`Skipped: ${skipped.reason}\n\nForce-send anyway? (Will send outside the configured schedule.)`);
            if (ok) return runCampaign(id, true);
            toast(`Skipped — ${skipped.reason}`, 'info');
            return;
        }
        toast(`Campaign executed: ${totalSent} emails sent`, 'success');
        loadCampaigns();
        if (currentPage === 'campaign-detail') loadCampaignDetail();
    } catch (e) {
        toast(`Failed: ${e.message}`, 'error');
    }
}

let campaignStepCount = 1;

function addCampaignStep() {
    campaignStepCount++;
    const container = document.getElementById('campaignSteps');
    const div = document.createElement('div');
    div.className = 'step-card';
    div.innerHTML = `
        <div class="step-header">
            <span class="step-badge">Step ${campaignStepCount}</span>
            <span class="step-label">Follow-up (after delay)</span>
        </div>
        <div class="form-row">
            <div class="form-group">
                <label>Delay (days after previous step)</label>
                <input type="number" name="step_${campaignStepCount}_delay" value="3" min="1">
            </div>
            <div class="form-group">
                <label>Send If</label>
                <select name="step_${campaignStepCount}_send_if">
                    <option value="no_reply">No Reply</option>
                    <option value="no_open">No Open</option>
                    <option value="always">Always</option>
                    <option value="opened">Opened</option>
                    <option value="clicked">Clicked</option>
                </select>
            </div>
        </div>
        <div class="form-group">
            <label>Subject Line</label>
            <input type="text" name="step_${campaignStepCount}_subject" required placeholder="Re: {{first_name}}, following up...">
        </div>
        <div class="form-group">
            <label>Email Body (HTML)</label>
            <textarea name="step_${campaignStepCount}_body" rows="5" required placeholder="Hi {{first_name}},&#10;&#10;Just bumping this..."></textarea>
        </div>
    `;
    container.appendChild(div);
}

async function submitCreateCampaign(e) {
    e.preventDefault();
    const form = e.target;
    const fd = new FormData(form);
    const data = Object.fromEntries(fd);

    // Create campaign
    const campaignData = {
        name: data.name,
        description: data.description || '',
        campaign_type: data.campaign_type,
        target_tags: data.target_tags ? data.target_tags.split(',').map(t => t.trim()).filter(Boolean) : [],
        target_statuses: ['new'],
        sending_window_start: data.sending_window_start || '09:00',
        sending_window_end: data.sending_window_end || '17:00',
    };

    try {
        const campaign = await api('/api/campaigns', { method: 'POST', body: JSON.stringify(campaignData) });

        // Add steps
        for (let i = 1; i <= campaignStepCount; i++) {
            const subject = data[`step_${i}_subject`];
            const body = data[`step_${i}_body`];
            if (!subject || !body) continue;

            const stepData = {
                subject,
                body_html: body,
                delay_days: parseInt(data[`step_${i}_delay`] || (i === 1 ? 0 : 3)),
                send_if: data[`step_${i}_send_if`] || 'always',
            };
            await api(`/api/campaigns/${campaign.id}/steps`, { method: 'POST', body: JSON.stringify(stepData) });
        }

        toast('Campaign created successfully!', 'success');
        hideModal('createCampaignModal');
        form.reset();
        campaignStepCount = 1;
        document.getElementById('campaignSteps').innerHTML = `
            <div class="step-card" data-step="1">
                <div class="step-header"><span class="step-badge">Step 1</span><span class="step-label">Initial Email</span></div>
                <div class="form-group"><label>Subject Line</label><input type="text" name="step_1_subject" required placeholder="Hi {{first_name}}, quick question about {{company}}"></div>
                <div class="form-group"><label>Email Body (HTML)</label><textarea name="step_1_body" rows="6" required placeholder="Hi {{first_name}},&#10;&#10;I noticed you're..."></textarea></div>
            </div>
        `;
        loadCampaigns();
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

// ── Analytics ──

async function loadAnalytics() {
    try {
        const data = await api('/api/analytics/overview');
        const campaigns = await api('/api/campaigns');

        // Campaign performance table
        const tbody = document.getElementById('analyticsTable');
        if (campaigns.length) {
            const detailed = await Promise.all(
                campaigns.map(c => api(`/api/campaigns/${c.id}`).catch(() => c))
            );
            tbody.innerHTML = detailed.map(c => `
                <tr>
                    <td><strong>${c.campaign || c.name}</strong></td>
                    <td><span class="badge badge-${c.status}">${c.status}</span></td>
                    <td>${num(c.total_sent || 0)}</td>
                    <td>${c.open_rate || 0}%</td>
                    <td>${c.click_rate || 0}%</td>
                    <td>${c.reply_rate || 0}%</td>
                    <td>${num(c.bounced || 0)}</td>
                </tr>
            `).join('');
        } else {
            tbody.innerHTML = '<tr><td colspan="7" class="empty-state">No campaigns to analyze yet</td></tr>';
        }

        // Engagement funnel
        const emails = data.emails || {};
        const maxVal = Math.max(emails.total_sent || 1, 1);
        document.getElementById('engagementFunnel').innerHTML = [
            { label: 'Sent', value: emails.total_sent || 0, color: 'var(--blue)' },
            { label: 'Opened', value: emails.opened || 0, color: 'var(--green)' },
            { label: 'Clicked', value: emails.clicked || 0, color: 'var(--purple)' },
            { label: 'Replied', value: emails.replied || 0, color: 'var(--orange)' },
        ].map(f => `
            <div class="funnel-step">
                <span class="funnel-label">${f.label}</span>
                <div class="funnel-bar" style="width: ${Math.max(f.value / maxVal * 100, 8)}%; background: ${f.color}">
                    ${num(f.value)}
                </div>
            </div>
        `).join('');

        // 24h events
        const events = data.last_24h_events || {};
        document.getElementById('eventStats24h').innerHTML = [
            { label: 'Opens', value: events.opens || 0, color: 'var(--green)' },
            { label: 'Clicks', value: events.clicks || 0, color: 'var(--purple)' },
            { label: 'Replies', value: events.replies || 0, color: 'var(--orange)' },
            { label: 'Bounces', value: events.bounces || 0, color: 'var(--red)' },
        ].map(e => `
            <div class="event-stat">
                <span class="event-stat-value" style="color: ${e.color}">${e.value}</span>
                <span class="event-stat-label">${e.label}</span>
            </div>
        `).join('');

    } catch (e) {
        console.error('Analytics load error', e);
    }
}

// ── Email Logs ──

async function loadEmailLogs() {
    try {
        const status = document.getElementById('logStatusFilter').value;
        const params = new URLSearchParams({ limit: 50 });
        if (status) params.set('status', status);

        const logs = await api(`/api/analytics/email-logs?${params}`);
        const tbody = document.getElementById('emailLogsTable');

        if (!logs.length) {
            tbody.innerHTML = '<tr><td colspan="8" class="empty-state">No email logs yet</td></tr>';
            return;
        }

        tbody.innerHTML = logs.map(l => `
            <tr>
                <td>${l.to}</td>
                <td>${l.from}</td>
                <td>${l.subject || '-'}</td>
                <td><span class="badge badge-${l.status}">${l.status}</span></td>
                <td><span class="badge ${l.opened ? 'badge-yes' : 'badge-no'}">${l.opened ? 'Yes' : 'No'}</span></td>
                <td><span class="badge ${l.clicked ? 'badge-yes' : 'badge-no'}">${l.clicked ? 'Yes' : 'No'}</span></td>
                <td><span class="badge ${l.replied ? 'badge-yes' : 'badge-no'}">${l.replied ? 'Yes' : 'No'}</span></td>
                <td>${l.sent_at ? timeAgo(l.sent_at) : '-'}</td>
            </tr>
        `).join('');
    } catch (e) {
        console.error('Logs load error', e);
    }
}

// ── Suppressions ──

async function loadSuppressions() {
    try {
        const items = await api('/api/suppressions');
        const tbody = document.getElementById('suppressionsTable');

        if (!items.length) {
            tbody.innerHTML = '<tr><td colspan="3" class="empty-state">No suppressions</td></tr>';
            return;
        }

        tbody.innerHTML = items.map(s => `
            <tr>
                <td>${s.email}</td>
                <td><span class="badge badge-${s.reason === 'bounce' ? 'bounced' : s.reason === 'unsubscribe' ? 'unsubscribed' : 'draft'}">${s.reason}</span></td>
                <td>${s.created_at}</td>
            </tr>
        `).join('');
    } catch (e) {
        console.error('Suppressions load error', e);
    }
}

async function submitAddSuppression(e) {
    e.preventDefault();
    const form = e.target;
    const data = Object.fromEntries(new FormData(form));

    try {
        await api('/api/suppressions', { method: 'POST', body: JSON.stringify(data) });
        toast('Email suppressed', 'success');
        hideModal('addSuppressionModal');
        form.reset();
        loadSuppressions();
    } catch (e) {
        toast(`Error: ${e.message}`, 'error');
    }
}

// ── Modals ──

function showModal(id) {
    document.getElementById(id).classList.add('active');
}

function hideModal(id) {
    document.getElementById(id).classList.remove('active');
}

// Close modal on overlay click
document.querySelectorAll('.modal-overlay').forEach(overlay => {
    overlay.addEventListener('click', (e) => {
        if (e.target === overlay) overlay.classList.remove('active');
    });
});

// Close on Escape
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
        document.querySelectorAll('.modal-overlay.active').forEach(m => m.classList.remove('active'));
    }
});

// ── Toast Notifications ──

function toast(message, type = 'info') {
    const container = document.getElementById('toastContainer');
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
        el.style.opacity = '0';
        el.style.transform = 'translateX(100%)';
        setTimeout(() => el.remove(), 300);
    }, 3500);
}

// ── Utilities ──

function num(n) {
    return n.toLocaleString();
}

function timeAgo(dateStr) {
    if (!dateStr || dateStr === 'None') return '-';
    const date = new Date(dateStr);
    const diff = (Date.now() - date.getTime()) / 1000;
    if (diff < 60) return 'just now';
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return `${Math.floor(diff / 86400)}d ago`;
}

// ── Init ──

function routeFromHash() {
    const hash = location.hash.replace(/^#\//, '');
    if (!hash) return;
    const [page, ...rest] = hash.split('/');
    if (page === 'campaign' && rest[0]) {
        currentCampaignId = rest[0];
        navigateTo('campaign-detail');
    } else if (page) {
        // Validate page name exists
        if (document.getElementById(`page-${page}`)) {
            navigateTo(page);
        }
    }
}

window.addEventListener('hashchange', routeFromHash);

(async function init() {
    await loadCurrentUser();
    await loadWorkspaces();
    // Pick page from URL hash, fall back to dashboard
    if (location.hash) {
        routeFromHash();
    } else {
        loadDashboard();
    }
    refreshInboxBadge();
    setInterval(refreshInboxBadge, 60000);
})();

// Hook manage workspaces modal
document.getElementById('manageWorkspacesModal')?.addEventListener('transitionstart', loadManageWorkspaces);
const _origShowModal = window.showModal;
window.showModal = function(id) {
    _origShowModal(id);
    if (id === 'manageWorkspacesModal') loadManageWorkspaces();
};
