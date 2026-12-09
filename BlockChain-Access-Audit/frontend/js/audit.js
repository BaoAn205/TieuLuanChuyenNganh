const API = (window.APP_CONFIG?.API_BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
const $ = (selector) => document.querySelector(selector);
let nextCursor = null;
let loadedEvents = [];

function walletStatus(message, connected = false) {
	$('#auditWalletStatus').textContent = message;
	$('#auditWalletStatus').className = `wallet-status ${connected ? 'connected' : ''}`;
}

function status(message, type = '') {
	$('#status').textContent = message;
	$('#status').className = `status ${type}`;
}

function escapeHtml(value) {
	return String(value ?? '').replace(/[&<>"']/g, (character) => ({
		'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
	})[character]);
}

async function callApi(path, options = {}) {
	const token = localStorage.getItem('sessionToken');
	const response = await fetch(API + path, {
		...options,
		headers: {
			'Content-Type': 'application/json',
			...(token ? { Authorization: `Bearer ${token}` } : {}),
			...(options.headers || {}),
		},
	});
	const responseText = await response.text();
	let data;
	try {
		data = responseText ? JSON.parse(responseText) : {};
	} catch {
		data = { detail: responseText || `API returned HTTP ${response.status}` };
	}
    if (!response.ok) {
        const auditId = response.headers.get('X-Audit-Event-Id');
        const auditNote = auditId ? ` (Audit #${auditId})` : response.headers.get('X-Audit-Recorded') === 'false' ? ' (Audit logging unavailable)' : '';
        throw new Error(`${data.detail || 'Request failed'}${auditNote}`);
    }
	return data;
}

function activeFilters() {
	const query = new URLSearchParams();
	const values = {
		userId: $('#filterUser').value.trim(),
		sourceIp: $('#filterSourceIp').value.trim(),
		role: $('#filterRole').value,
		action: $('#filterAction').value,
        result: $('#filterResult').value,
		blockchainStatus: $('#filterChain').value,
	};
	for (const [key, value] of Object.entries(values)) {
		if (value) query.set(key, value);
	}
	if ($('#filterFrom').value) query.set('from', new Date($('#filterFrom').value).toISOString());
	if ($('#filterTo').value) query.set('to', new Date($('#filterTo').value).toISOString());
	return query.toString();
}

function renderEvents(events) {
	$('#eventCount').textContent = events.length;
	$('#events').innerHTML = events.length ? events.map((event) => `
		<tr>
			<td>#${event.eventId}</td>
			<td>${escapeHtml(event.userId)}</td>
			<td>${escapeHtml(event.sourceIp)}</td>
			<td>${escapeHtml(event.role)}</td>
			<td>${escapeHtml(event.action)}</td>
			<td>${escapeHtml(event.resource)}</td>
            <td>${escapeHtml(event.result)}${event.details?.reasonCode ? `<small>${escapeHtml(event.details.reasonCode)} / ${escapeHtml(event.details.category)}</small>` : ''}</td>
			<td>${escapeHtml(event.timestamp)}</td>
			<td>${event.blockchainTxHash
				? `<code title="${escapeHtml(event.blockchainTxHash)}">${escapeHtml(event.blockchainTxHash.slice(0, 12))}…</code><small>Block ${event.blockchainBlockNumber} · log ${event.blockchainLogIndex}</small>`
                : escapeHtml(event.blockchainStatus === 'pending' ? 'Pending blockchain' : event.blockchainStatus === 'failed' ? 'Anchoring failed' : 'Off-chain only')}</td>
			<td><button class="verify-button" type="button" data-verify-id="${event.eventId}">Verify</button></td>
			<td><button class="verify-button" type="button" data-detail-id="${event.eventId}">Details</button></td>
		</tr>
	`).join('') : '<tr><td colspan="11">Không có Audit Event phù hợp.</td></tr>';
}

async function loadEvents(userRole, append = false) {
	try {
		const role = userRole || $('#auditCurrentUserRole').textContent.trim();
		if (!append) {
			nextCursor = null;
			loadedEvents = [];
		}
		const page = new URLSearchParams({ limit: '50' });
		if (append && nextCursor !== null) page.set('cursor', String(nextCursor));
		let data;
		if (role === 'CUSTOMER') {
			data = await callApi(`/api/audit/my-logs?${page}`);
			status(`Loaded ${data.events.length} of your audit events. Use Verify to check integrity.`, 'success');
		} else {
			const filters = new URLSearchParams(activeFilters());
			for (const [key, value] of filters) page.set(key, value);
			data = await callApi(`/api/audit/logs?${page}`);
			status(`${data.events.length} audit event(s) loaded in this page.`, 'success');
		}
		const events = data.events || data.logs || [];
		loadedEvents = append ? [...loadedEvents, ...events] : events;
		nextCursor = data.nextCursor ?? null;
		renderEvents(loadedEvents);
		$('#loadMore').hidden = nextCursor === null;
	} catch (error) {
		status(error.message, 'error');
	}
}

function detailFields(event) {
	const rows = [
		['Event ID', event.eventId], ['User', event.userId], ['Role', event.role],
		['Action', event.action], ['Resource', event.resource], ['Timestamp', event.timestamp],
		['Source IP', event.sourceIp], ['Result', event.result], ['Risk level', event.riskLevel],
		['Data hash', event.dataHash], ['Hash version', event.hashVersion],
        ['Anchor status', event.blockchainStatus], ['Anchor retry count', event.anchorAttempts],
        ['Anchor error', event.anchorError || 'None'],
		['Transaction hash', event.blockchainTxHash || 'Not recorded'],
		['Block number', event.blockchainBlockNumber ?? 'Not recorded'],
		['Log index', event.blockchainLogIndex ?? 'Not recorded'], ['Details', JSON.stringify(event.details)],
	];
	const container = $('#auditDetailFields');
	container.replaceChildren();
	for (const [label, value] of rows) {
		const row = document.createElement('div');
		const term = document.createElement('dt');
		const description = document.createElement('dd');
		term.textContent = label;
		description.textContent = String(value);
		row.append(term, description);
		container.append(row);
	}
	const role = $('#auditCurrentUserRole').textContent.trim();
	if (event.details?.restrictedAccount && ['ADMIN', 'AUDITOR'].includes(role)) {
		const review = document.createElement('section');
		const button = document.createElement('button');
		button.type = 'button';
		button.className = 'secondary';
		button.textContent = 'Review transfer restriction';
		const output = document.createElement('p');
		output.setAttribute('role', 'status');
		review.append(button, output);
		container.after(review);
		$('#auditDetailDialog').addEventListener('close', () => review.remove(), { once: true });
		button.addEventListener('click', async () => {
			button.disabled = true;
			const path = `/api/audit/logs/${encodeURIComponent(event.eventId)}/reconcile`;
			try {
				const preview = await callApi(path);
				output.textContent = `${preview.accountId} · Current balance: ${preview.currentBalance} VND · Verified balance: ${preview.verifiedBalance} VND · Checkpoint #${preview.checkpointId}`;
				if (role === 'ADMIN') {
					const reason = document.createElement('textarea');
					reason.setAttribute('aria-label', 'Reconciliation reason');
					reason.placeholder = 'Reconciliation reason (10–500 characters)';
					reason.maxLength = 500;
					const approve = document.createElement('button');
					approve.type = 'button';
					approve.className = 'primary';
					approve.textContent = 'Restore balance and allow transfers';
					review.append(reason, approve);
					approve.addEventListener('click', async () => {
						if (reason.value.trim().length < 10) {
							reason.focus();
							return;
						}
						approve.disabled = true;
						try {
							const result = await callApi(path, {
								method: 'POST',
								body: JSON.stringify({ ...preview, reason: reason.value.trim() }),
							});
							output.textContent = `${result.message}. Audit #${result.audit.eventId}.`;
							reason.remove();
							approve.remove();
						} catch (error) {
							output.textContent = error.message;
							approve.disabled = false;
						}
					});
				}
			} catch (error) {
				output.textContent = error.message;
				button.disabled = false;
			}
		});
	}
	$('#auditDetailDialog').showModal();
}

async function openAuditEvent(eventId) {
	try {
		const result = await callApi(`/api/audit/logs/${encodeURIComponent(eventId)}`);
		detailFields(result.event);
	} catch (error) {
		status(error.message, 'error');
	}
}

$('#auditLookupForm').addEventListener('submit', async (event) => {
	event.preventDefault();
	const button = event.currentTarget.querySelector('button');
	button.disabled = true;
	try {
		await openAuditEvent($('#auditLookupId').value.trim());
	} finally {
		button.disabled = false;
	}
});

$('#events').addEventListener('click', async (event) => {
	const verifyButton = event.target.closest('[data-verify-id]');
	const detailButton = event.target.closest('[data-detail-id]');
	if (verifyButton) {
		verifyButton.disabled = true;
		try {
			const result = await callApi('/api/verify-integrity', {
				method: 'POST',
				body: JSON.stringify({ eventId: Number(verifyButton.dataset.verifyId) }),
			});
            verifyButton.textContent = result.integrityStatus === 'PENDING' ? 'PENDING' : result.verified ? (result.onChainVerified === true ? 'ON-CHAIN MATCH' : 'LOCAL ONLY') : 'MISMATCH';
            verifyButton.disabled = false;
			verifyButton.classList.toggle('verified', result.verified && result.onChainVerified === true);
			verifyButton.classList.toggle('invalid', !result.verified);
            const check = value => value === null || value === undefined ? 'not checked' : value ? 'MATCH' : 'MISMATCH';
            status(`${result.message}. Local hash: ${check(result.auditHashMatch)}; blockchain: ${check(result.onChainVerified)}; current balance: ${check(result.balanceMatch)} (${result.balanceScope}); transaction: ${check(result.transactionMatch)}.`, !result.verified ? 'error' : result.onChainVerified === true ? 'success' : '');
		} catch (error) {
			verifyButton.disabled = false;
			status(error.message, 'error');
		}
	}
	if (detailButton) {
		await openAuditEvent(detailButton.dataset.detailId);
	}
});

$('#auditFilters').addEventListener('submit', (event) => {
	event.preventDefault();
	loadEvents();
});
$('#clearFilters').addEventListener('click', () => {
	$('#auditFilters').reset();
	loadEvents();
});
$('#refresh').addEventListener('click', () => loadEvents());
$('#loadMore').addEventListener('click', () => loadEvents(undefined, true));

$('#accountIntegrityForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = event.target.querySelector('button');
    button.disabled = true;
    const output = $('#accountIntegrityStatus');
    try {
        const data = await callApi(`/api/accounts/${encodeURIComponent($('#integrityAccountId').value.trim())}/integrity`);
        output.textContent = `${data.accountId}: ${data.integrityStatus}. ${data.message}`;
        output.className = `status ${data.integrityStatus === 'ONCHAIN_MATCH' ? 'success' : data.integrityStatus === 'MISMATCH' ? 'error' : ''}`;
    } catch (error) {
        output.textContent = `Verification unavailable: ${error.message}`;
        output.className = 'status error';
    } finally {
        button.disabled = false;
    }
});

$('#connectAuditWallet').addEventListener('click', async () => {
	try {
		const address = await window.BancollectWallet.connect();
		walletStatus(`Connected: ${address.slice(0, 6)}…${address.slice(-4)}`, true);
	} catch (error) {
		walletStatus(error.message);
	}
});

window.addEventListener('walletchange', (event) => {
	const address = event.detail.address;
	walletStatus(address ? `Connected: ${address.slice(0, 6)}…${address.slice(-4)}` : 'Wallet disconnected');
});

$('#auditLoginForm').addEventListener('submit', async (event) => {
	event.preventDefault();
	try {
		const walletAddress = window.BancollectWallet.address;
		if (!walletAddress) throw new Error('Connect the assigned Auditor wallet first.');
		const data = await callApi('/api/login', {
			method: 'POST',
			body: JSON.stringify({
				userId: $('#auditUserId').value,
				password: $('#auditPassword').value,
				walletAddress,
			}),
		});
		localStorage.setItem('sessionToken', data.sessionToken);
		walletStatus(`Connected: ${walletAddress.slice(0, 6)}…${walletAddress.slice(-4)}`, true);
		await checkCurrentSession();
	} catch (error) {
		status(error.message, 'error');
	}
});

const handleLogout = async () => {
	try {
		await callApi('/api/logout', { method: 'POST' });
	} catch (e) {
		// Ignore logout error
	} finally {
		localStorage.removeItem('sessionToken');
		walletStatus('Wallet not connected', false);
		await checkCurrentSession();
	}
};

$('#auditLogoutButton').addEventListener('click', handleLogout);
$('#customerLogoutBtn').addEventListener('click', handleLogout);

async function checkCurrentSession() {
	const token = localStorage.getItem('sessionToken');
	if (!token) {
		$('#auditSessionPanel').hidden = true;
		$('#customerBlockedNotice').hidden = true;
		$('#auditLoginForm').hidden = false;
		$('#auditFilters').hidden = true;
		$('#auditWorkspace').hidden = false;
		$('#events').innerHTML = '<tr><td colspan="11">Vui lòng kết nối ví MetaMask và đăng nhập tài khoản Auditor hoặc Admin.</td></tr>';
		$('#eventCount').textContent = '0';
		status('Đăng nhập Auditor hoặc Admin để xem và xác minh logs.', '');
		return;
	}

	try {
		const data = await callApi('/api/me');
		const user = data.user;
		$('#auditCurrentUserName').textContent = user.full_name;
		$('#auditCurrentUserRole').textContent = user.role;
		$('#auditCurrentWallet').textContent = user.walletAddress ? `${user.walletAddress.slice(0, 6)}…${user.walletAddress.slice(-4)}` : '';

		if (user.role === 'CUSTOMER') {
			$('#auditSessionPanel').hidden = false;
			$('#customerBlockedNotice').hidden = false;
			$('#auditLoginForm').hidden = true;
			$('#auditFilters').hidden = true;
			$('#auditWorkspace').hidden = true;
			status('Khu vực giới hạn: Khách hàng (Customer) không có quyền truy cập trang Kiểm toán.', 'error');
			return;
		}

		$('#auditSessionPanel').hidden = false;
		$('#customerBlockedNotice').hidden = true;
		$('#auditLoginForm').hidden = true;
		$('#auditFilters').hidden = false;
		$('#auditWorkspace').hidden = false;

		await loadEvents(user.role);
	} catch (error) {
		localStorage.removeItem('sessionToken');
		$('#auditSessionPanel').hidden = true;
		$('#customerBlockedNotice').hidden = true;
		$('#auditLoginForm').hidden = false;
		$('#auditFilters').hidden = true;
		$('#auditWorkspace').hidden = false;
		$('#events').innerHTML = '<tr><td colspan="11">Phiên làm việc đã hết hạn. Vui lòng đăng nhập lại.</td></tr>';
		$('#eventCount').textContent = '0';
		status(error.message, 'error');
	}
}

checkCurrentSession();
