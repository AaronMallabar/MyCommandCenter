(function () {
    "use strict";

    let appState = null;
    let statsCache = null;
    let activeTab = "today";
    let houseFilter = "all";
    let workProjectFilter = "all";
    let showBacklog = true;
    let completedTrayOpen = false;
    let dismissedTrayOpen = false;
    let expandedSubtasks = new Set();

    let draftSubtasks = [];
    let pushTargetTaskId = null;
    let selectedProjectColor = "#38bdf8";

    let weekendPlannerData = null;
    let weekendAssignments = {};
    let weekendSummaryText = "";

    let weekPlanDraft = {};
    let weekPlanSummaryText = "";

    function escapeHtml(str) {
        if (str === null || str === undefined) return "";
        return String(str)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function formatMinutes(mins) {
        const m = parseInt(mins || 0, 10);
        if (!m || m <= 0) return "0m";
        if (m < 60) return `${m}m`;
        const h = Math.floor(m / 60);
        const rem = m % 60;
        return rem ? `${h}h ${rem}m` : `${h}h`;
    }

    function formatTaskEstimate(task) {
        const mins = parseInt((task && task.estimated_minutes) || 0, 10);
        if (!mins || mins <= 0) return "";
        const unit = task.estimated_unit;
        if (unit === "days" || (!unit && mins >= 480 && mins % 240 === 0)) {
            const d = Number((mins / 480).toFixed(2));
            return `${d}d`;
        }
        return formatMinutes(mins);
    }

    function splitMinutesForInput(mins, preferredUnit) {
        if (!mins || mins <= 0) return { val: "", unit: "hours" };
        let unit = preferredUnit;
        if (!["minutes", "hours", "days"].includes(unit)) {
            if (mins >= 480 && mins % 240 === 0) unit = "days";
            else if (mins >= 60) unit = "hours";
            else unit = "minutes";
        }
        if (unit === "days") return { val: Number((mins / 480).toFixed(2)), unit: "days" };
        if (unit === "hours") return { val: Number((mins / 60).toFixed(2)), unit: "hours" };
        return { val: Math.round(mins), unit: "minutes" };
    }

    function formatDisplayDate(isoStr) {
        if (!isoStr) return "";
        const parts = isoStr.split("-");
        if (parts.length !== 3) return isoStr;
        const d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
        return d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
    }

    function showToast(msg) {
        const container = document.getElementById("toast-container");
        if (!container) return;
        const el = document.createElement("div");
        el.className = "toast";
        el.textContent = msg;
        container.appendChild(el);
        setTimeout(() => {
            el.style.opacity = "0";
            el.style.transition = "opacity 0.25s ease";
            setTimeout(() => el.remove(), 260);
        }, 2600);
    }

    function playChime(celebrate) {
        if (!appState || !appState.settings || !appState.settings.sound_enabled) return;
        try {
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) return;
            const ctx = new AudioCtx();
            const notes = celebrate ? [523.25, 659.25, 783.99, 1046.5] : [587.33, 880];
            notes.forEach((freq, idx) => {
                const osc = ctx.createOscillator();
                const gain = ctx.createGain();
                osc.type = "sine";
                osc.frequency.value = freq;
                const start = ctx.currentTime + idx * 0.065;
                gain.gain.setValueAtTime(0.001, start);
                gain.gain.exponentialRampToValueAtTime(celebrate ? 0.09 : 0.05, start + 0.015);
                gain.gain.exponentialRampToValueAtTime(0.001, start + (celebrate ? 0.3 : 0.14));
                osc.connect(gain);
                gain.connect(ctx.destination);
                osc.start(start);
                osc.stop(start + 0.35);
            });
        } catch (_) {
            // Audio optional
        }
    }

    function launchConfetti() {
        const canvas = document.getElementById("confetti-canvas");
        if (!canvas) return;
        const ctx = canvas.getContext("2d");
        canvas.width = window.innerWidth;
        canvas.height = window.innerHeight;
        const colors = ["#4ade80", "#38bdf8", "#818cf8", "#f59e0b", "#f472b6", "#f8fafc"];
        const pieces = Array.from({ length: 75 }, () => ({
            x: Math.random() * canvas.width,
            y: -20 - Math.random() * 120,
            vx: (Math.random() - 0.5) * 5,
            vy: 3 + Math.random() * 4.5,
            size: 5 + Math.random() * 6,
            color: colors[Math.floor(Math.random() * colors.length)],
            rot: Math.random() * Math.PI * 2,
            vr: (Math.random() - 0.5) * 0.2,
        }));

        let frames = 0;
        function tick() {
            frames++;
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            pieces.forEach((p) => {
                p.x += p.vx;
                p.y += p.vy;
                p.vy += 0.08;
                p.rot += p.vr;
                ctx.save();
                ctx.translate(p.x, p.y);
                ctx.rotate(p.rot);
                ctx.fillStyle = p.color;
                ctx.fillRect(-p.size / 2, -p.size / 2, p.size, p.size * 0.65);
                ctx.restore();
            });
            if (frames < 115) {
                requestAnimationFrame(tick);
            } else {
                ctx.clearRect(0, 0, canvas.width, canvas.height);
            }
        }
        requestAnimationFrame(tick);

        const hero = document.querySelector(".hero-card");
        if (hero) {
            hero.classList.add("celebrating");
            setTimeout(() => hero.classList.remove("celebrating"), 2400);
        }
    }

    async function apiFetch(url, options = {}) {
        const opts = Object.assign({ headers: {} }, options);
        if (opts.body && typeof opts.body === "object") {
            opts.headers["Content-Type"] = "application/json";
            opts.body = JSON.stringify(opts.body);
        }
        const resp = await fetch(url, opts);
        if (resp.status === 401) {
            window.location.href = "/login?next=" + encodeURIComponent(window.location.pathname);
            throw new Error("Unauthorized");
        }
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            throw new Error(data.error || `Request failed (${resp.status})`);
        }
        return data;
    }

    async function loadState() {
        appState = await apiFetch("/tasks/api/state");
        renderAll();
    }

    function renderAll() {
        if (!appState) return;
        renderHero();
        renderPlannerBanner();
        renderActiveTab();
    }

    function renderHero() {
        const sum = appState.today_summary || {};
        const done = sum.done_today || 0;
        const due = sum.due_today || 0;
        const pct = due > 0 ? Math.min(100, Math.round((done / due) * 100)) : 0;

        const circ = 2 * Math.PI * 35; // 219.91
        const ring = document.getElementById("hero-ring-fg");
        if (ring) {
            ring.style.strokeDashoffset = (circ * (1 - pct / 100)).toFixed(2);
        }

        document.getElementById("hero-fraction").textContent = `${done}/${due}`;
        document.getElementById("hero-streak").textContent = `🔥 ${sum.streak || 0}d`;
        document.getElementById("hero-date-label").textContent = formatDisplayDate(appState.today);
        const minsLeft = sum.today_minutes_left || 0;
        document.getElementById("hero-time-left").textContent =
            minsLeft > 0 ? `⏱ ${formatMinutes(minsLeft)} left` : "✅ Clear";

        const pts = sum.points_today || 0;
        const goal = sum.daily_goal || 100;
        const ptsPct = Math.min(100, Math.round((pts / Math.max(1, goal)) * 100));
        document.getElementById("hero-points-text").textContent = `${pts} / ${goal} pts`;
        document.getElementById("hero-points-fill").style.width = `${ptsPct}%`;
    }

    function renderPlannerBanner() {
        const slot = document.getElementById("planner-banner-slot");
        const p = appState.planner_prompts || {};
        if (!p.show_weekend_prompt && !p.show_week_prompt && !p.show_review_prompt) {
            slot.innerHTML = "";
            return;
        }
        const weekBtnLabel = escapeHtml(p.week_planner_label || "Plan My Week");
        const weekendBtnLabel = escapeHtml(p.weekend_planner_label || "Plan My Weekend");
        let msg = "";
        if (p.is_friday) {
            msg = "<strong>Friday Wrap-Up:</strong> Review what you accomplished this week, plan next week's priorities, or map out weekend chores.";
        } else if (p.show_weekend_prompt) {
            msg = "<strong>Weekend Approaching:</strong> Ready to plan realistic chores around the weekend weather?";
        } else if (p.show_review_prompt) {
            msg = "<strong>Weekly Review:</strong> Look back at your wins and tidy up unfinished work before Monday.";
        } else {
            msg = "<strong>Work Week Planning:</strong> Review priorities, check time estimates, and push overflow to Backlog.";
        }

        slot.innerHTML = `
            <div class="planner-banner">
                <div class="planner-banner-text">${msg}</div>
                <div class="planner-banner-actions">
                    ${p.show_review_prompt ? `<button type="button" class="cta-planner-btn" onclick="openWeekReview()">🧾 Review Week</button>` : ""}
                    ${p.show_week_prompt ? `<button type="button" class="cta-planner-btn" onclick="openWeekPlanner()">${p.has_week_plan ? "✏️" : "📅"} ${weekBtnLabel}</button>` : ""}
                    ${p.show_weekend_prompt ? `<button type="button" class="cta-planner-btn" onclick="openWeekendPlanner()">${p.has_weekend_plan ? "✏️" : "☀️"} ${weekendBtnLabel}</button>` : ""}
                </div>
            </div>
        `;
    }

    window.switchTab = function (tab) {
        activeTab = tab;
        document.querySelectorAll(".module-tab").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.tab === tab);
        });
        if (tab === "stats") {
            loadStatsAndRender();
        } else {
            renderActiveTab();
        }
    };

    function getProjectById(pid) {
        if (!pid || !appState || !appState.projects) return null;
        return appState.projects.find((p) => p.id === pid) || null;
    }

    function renderUrgencyChip(urgency) {
        if (!urgency) return "";
        const lvl = Number(urgency.level || 1);
        const segs = [1, 2, 3, 4, 5, 6].map((i) => `<span class="urgency-seg ${i <= lvl ? "on" : ""}"></span>`).join("");
        return `
            <span class="urgency-chip urgency-${escapeHtml(urgency.zone)}" title="${urgency.elapsed_days}d since last done / ${urgency.interval_days}d cycle">
                <span class="urgency-seg-bar">${segs}</span>
                <span>${escapeHtml(urgency.label)}</span>
            </span>
        `;
    }

    function renderTaskCard(task, opts = {}) {
        const done = !!task.completed_today;
        const dismissed = !!task.dismissed_today;
        const isWeekly = task.schedule_type === "weekly_target";
        const draggable = !!(opts && opts.draggable && !done && !dismissed);
        const allowNotToday = !!(opts && opts.allowNotToday && !done && !dismissed);
        const tpd = Math.max(1, Number(task.times_per_day || 1));
        const count = Number(task.today_count || 0);
        const partial = !done && count > 0;
        const proj = getProjectById(task.project_id);

        let checkContent = "";
        if (dismissed) {
            checkContent = "⊘";
        } else if (done) {
            checkContent = isWeekly && count > 1 ? `${count}✓` : "✓";
        } else if (tpd > 1) {
            checkContent = `${count}/${tpd}`;
        }

        let pipsHtml = "";
        if (!isWeekly && tpd > 1) {
            const pips = Array.from({ length: tpd }, (_, i) =>
                `<span class="pip ${i < count ? "filled" : ""}"></span>`
            ).join("");
            pipsHtml = `<span class="pips-row" title="${count}/${tpd} today">${pips}</span>`;
        }

        const badges = [];
        if (task.section === "work") {
            badges.push(`<span class="badge badge-p${task.priority || 3}">P${task.priority || 3}</span>`);
        }
        if (proj) {
            badges.push(`<span class="badge"><span class="proj-dot" style="background:${escapeHtml(proj.color)}"></span>${escapeHtml(proj.name)}</span>`);
        }
        if (task.urgency && !done) {
            badges.push(renderUrgencyChip(task.urgency));
        }
        if (isWeekly) {
            const wc = Number(task.week_count || 0);
            const wt = Number(task.weekly_target || 1);
            const bc = Number(task.bonus_count || 0);
            badges.push(`<span class="badge ${task.week_met ? "badge-week-met" : ""}">${wc}/${wt} this week${task.week_met ? " ✓" : ""}</span>`);
            if (bc > 0) {
                badges.push(`<span class="badge badge-bonus">⭐ +${bc} bonus</span>`);
            }
        }
        if (task.is_overdue && task.days_overdue > 0) {
            badges.push(`<span class="badge badge-overdue">Overdue ${task.days_overdue}d</span>`);
        } else if (task.planned_day) {
            badges.push(`<span class="badge badge-planned">Planned ${formatDisplayDate(task.planned_day)}</span>`);
        } else if (task.due_date && task.section !== "habits") {
            if (task.due_date === appState.today) {
                badges.push(`<span class="badge badge-due-today">Due Today</span>`);
            } else if (task.days_until_due !== null && task.days_until_due > 0) {
                badges.push(`<span class="badge">Due in ${task.days_until_due}d</span>`);
            }
        }
        if (task.estimated_minutes) {
            badges.push(`<span class="badge">⏱ ${formatTaskEstimate(task)}</span>`);
        }
        badges.push(`<span class="badge">${escapeHtml(task.schedule_label || "One-off")}</span>`);
        if (task.streak > 0 && task.section === "habits") {
            badges.push(`<span class="badge badge-streak">🔥 ${task.streak}d</span>`);
        }
        if (task.outdoor) {
            badges.push(`<span class="badge">☀️ Outdoor</span>`);
        }
        if (task.last_completed_date && task.section === "house") {
            badges.push(`<span class="badge">Last: ${formatDisplayDate(task.last_completed_date)}</span>`);
        }
        badges.push(`<span class="badge badge-pts">+${task.points || 10} pts</span>`);

        const subs = task.subtasks || [];
        const hasSubs = subs.length > 0;
        const isExpanded = expandedSubtasks.has(task.id);
        let subBadge = "";
        if (hasSubs) {
            subBadge = `<button type="button" class="mini-act-btn" onclick="toggleSubtaskDrawer('${task.id}')" title="Toggle subtasks">☑️ ${task.subtasks_done}/${task.subtasks_total}</button>`;
        }

        let subtasksHtml = "";
        if (hasSubs && isExpanded) {
            subtasksHtml = `
                <div class="subtasks-box">
                    ${subs.map((s) => `
                        <label class="subtask-item ${s.done ? "done" : ""}">
                            <input type="checkbox" ${s.done ? "checked" : ""} onchange="toggleSubtaskDone('${task.id}', '${s.id}')">
                            <span>${escapeHtml(s.title)}</span>
                        </label>
                    `).join("")}
                </div>
            `;
        }

        const clickDelta = done ? -1 : 1;

        return `
            <div class="task-card ${done ? "is-done" : ""} ${dismissed ? "is-dismissed" : ""} ${task.is_overdue ? "is-overdue" : ""}" data-task-id="${task.id}">
                <div class="task-row">
                    ${draggable ? `<span class="drag-handle" title="Drag to prioritize" aria-label="Drag to reorder">⋮⋮</span>` : ""}
                    <button type="button" class="check-btn ${done ? "done" : partial ? "partial" : ""}"
                        onclick="${dismissed ? `handleDismissToday('${task.id}', true)` : `handleCheckTap('${task.id}', ${clickDelta})`}"
                        title="${dismissed ? "Restore to Today" : done ? "Undo completion" : "Check off"}">
                        ${checkContent}
                    </button>
                    <div class="task-main">
                        <div class="task-title-line">
                            <span class="task-title" onclick="openTaskModal('${task.id}')">${escapeHtml(task.title)}</span>
                            ${pipsHtml}
                        </div>
                        <div class="task-meta">${badges.join("")}</div>
                        ${subtasksHtml}
                    </div>
                    <div class="task-actions">
                        ${subBadge}
                        ${isWeekly && !dismissed && (done || task.week_met) ? `<button type="button" class="bonus-btn" onclick="handleCheckTap('${task.id}', 1)" title="Log an extra session for bonus points">+ Bonus</button>` : ""}
                        ${allowNotToday ? `<button type="button" class="not-today-btn" onclick="handleDismissToday('${task.id}', false)" title="Skip / mark Not Today">Not today</button>` : ""}
                        ${dismissed ? `<button type="button" class="mini-act-btn" onclick="handleDismissToday('${task.id}', true)" title="Undo Not Today">↩️</button>` : ""}
                        ${!isWeekly && tpd > 1 && count > 0 && !done ? `<button type="button" class="mini-act-btn" onclick="handleCheckTap('${task.id}', -1)" title="Decrement count">↩️</button>` : ""}
                        ${!done && !dismissed && task.section !== "habits" ? `<button type="button" class="mini-act-btn" onclick="openPushModal('${task.id}')" title="Push / Reschedule">⏭️</button>` : ""}
                        <button type="button" class="mini-act-btn" onclick="openTaskModal('${task.id}')" title="Edit">✏️</button>
                    </div>
                </div>
            </div>
        `;
    }

    function renderActiveTab() {
        const container = document.getElementById("tab-content");
        if (!appState) return;
        if (activeTab === "today") renderTodayView(container);
        else if (activeTab === "habits") renderHabitsView(container);
        else if (activeTab === "house") renderHouseView(container);
        else if (activeTab === "work") renderWorkView(container);
        else if (activeTab === "stats") renderStatsView(container);
    }

    function renderEmptyStarter(title, desc, sectionDefault) {
        return `
            <div class="empty-state">
                <h3>${escapeHtml(title)}</h3>
                <p>${escapeHtml(desc)}</p>
                <div class="empty-actions">
                    <button type="button" class="btn-primary" onclick="openTaskModal(null, '${sectionDefault}')">+ Add Task</button>
                    <button type="button" class="btn-secondary" onclick="seedSampleTasks()">✨ Load Sample Tasks</button>
                </div>
            </div>
        `;
    }

    function renderTodayView(container) {
        const allTasks = appState.tasks || [];
        const todayItems = allTasks.filter((t) => t.show_in_today);
        const pending = todayItems.filter((t) => !t.completed_today && !t.dismissed_today);
        const completed = todayItems.filter((t) => t.completed_today);
        const dismissed = todayItems.filter((t) => t.dismissed_today && !t.completed_today);

        if (allTasks.length === 0) {
            container.innerHTML = renderEmptyStarter(
                "Your command center is ready",
                "Add your daily habits, monthly house chores, or prioritized work tasks — or load starter examples to see everything in action.",
                "habits"
            );
            return;
        }

        const habits = pending.filter((t) => t.section === "habits");
        const house = pending.filter((t) => t.section === "house");
        const work = pending
            .filter((t) => t.section === "work")
            .sort((a, b) => (a.priority || 3) - (b.priority || 3));

        let html = "";

        if (pending.length === 0 && (completed.length > 0 || dismissed.length > 0)) {
            html += `
                <div class="empty-state" style="margin-bottom:1rem;">
                    <h3>🎉 All Today Tasks Complete!</h3>
                    <p>You cleared everything active for today. Grab another item from Work or House, or enjoy the win.</p>
                </div>
            `;
        } else if (pending.length === 0) {
            html += renderEmptyStarter(
                "Nothing scheduled for Today",
                "Check your House or Work tabs to pull items into today, or tap + to add a habit.",
                "habits"
            );
        }

        if (habits.length > 0) {
            const todOrder = { morning: 0, anytime: 1, evening: 2 };
            habits.sort((a, b) => (todOrder[a.time_of_day] ?? 1) - (todOrder[b.time_of_day] ?? 1));
            html += `
                <div class="group-header">
                    <div class="group-title"><span>🔁</span> Daily Habits</div>
                    <div class="group-count">${habits.length} left</div>
                </div>
                <div class="task-list">${habits.map((t) => renderTaskCard(t, { allowNotToday: true })).join("")}</div>
            `;
        }

        if (house.length > 0) {
            html += `
                <div class="group-header">
                    <div class="group-title"><span>🏡</span> House &amp; Personal</div>
                    <div class="group-count">${house.length} planned/due</div>
                </div>
                <div class="task-list">${house.map((t) => renderTaskCard(t, { allowNotToday: true })).join("")}</div>
            `;
        }

        if (work.length > 0) {
            html += `
                <div class="group-header">
                    <div class="group-title"><span>💼</span> Work Focus</div>
                    <div class="group-count">${work.length} queued</div>
                </div>
                <div class="task-list">${work.map((t) => renderTaskCard(t, { allowNotToday: true })).join("")}</div>
            `;
        }

        if (completed.length > 0) {
            html += `
                <button type="button" class="completed-toggle" onclick="toggleCompletedTray()">
                    <span>✅ Completed Today (${completed.length})</span>
                    <span>${completedTrayOpen ? "▲ Hide" : "▼ Show"}</span>
                </button>
                ${completedTrayOpen ? `<div class="task-list" style="margin-top:0.55rem;">${completed.map((t) => renderTaskCard(t)).join("")}</div>` : ""}
            `;
        }

        if (dismissed.length > 0) {
            html += `
                <button type="button" class="completed-toggle" onclick="toggleDismissedTray()">
                    <span>⊘ Skipped / Not Today (${dismissed.length})</span>
                    <span>${dismissedTrayOpen ? "▲ Hide" : "▼ Show"}</span>
                </button>
                ${dismissedTrayOpen ? `<div class="task-list" style="margin-top:0.55rem;">${dismissed.map((t) => renderTaskCard(t)).join("")}</div>` : ""}
            `;
        }

        container.innerHTML = html;
    }

    function renderHabitsView(container) {
        const habits = (appState.tasks || []).filter((t) => t.section === "habits" && t.status !== "archived");
        let html = `
            <div class="section-toolbar">
                <div class="group-title" style="margin:0;">🔁 All Daily &amp; Recurring Habits (${habits.length})</div>
                <button type="button" class="btn-primary" style="padding:0.42rem 0.85rem;font-size:0.8rem;" onclick="openTaskModal(null, 'habits')">+ Add Habit</button>
            </div>
        `;
        if (habits.length === 0) {
            html += renderEmptyStarter("No habits yet", "Track daily or multi-times-a-day routines like brushing teeth, stretching, or reading.", "habits");
            container.innerHTML = html;
            return;
        }

        const groups = [
            { key: "morning", label: "🌅 Morning" },
            { key: "anytime", label: "☀️ Anytime" },
            { key: "evening", label: "🌙 Evening" },
        ];
        groups.forEach((g) => {
            const list = habits.filter((h) => (h.time_of_day || "anytime") === g.key);
            if (list.length > 0) {
                html += `
                    <div class="group-header"><div class="group-title">${g.label}</div><div class="group-count">${list.length}</div></div>
                    <div class="task-list">${list.map((t) => renderTaskCard(t)).join("")}</div>
                `;
            }
        });
        container.innerHTML = html;
    }

    function renderHouseView(container) {
        const prompts = appState.planner_prompts || {};
        const allHouse = (appState.tasks || []).filter((t) => t.section === "house" && t.status === "active");
        const overdueCnt = allHouse.filter((t) => t.is_overdue).length;
        const urgentCnt = allHouse.filter((t) => t.urgency && t.urgency.level >= 5).length;
        const dueSoonCnt = allHouse.filter((t) => t.days_until_due !== null && t.days_until_due <= 7).length;
        const oneOffCnt = allHouse.filter((t) => t.schedule_type === "one_off").length;

        let filtered = allHouse;
        if (houseFilter === "overdue") filtered = allHouse.filter((t) => t.is_overdue);
        else if (houseFilter === "urgent") filtered = allHouse.filter((t) => t.urgency && t.urgency.level >= 5);
        else if (houseFilter === "soon") filtered = allHouse.filter((t) => t.days_until_due !== null && t.days_until_due <= 7);
        else if (houseFilter === "one_off") filtered = allHouse.filter((t) => t.schedule_type === "one_off");

        filtered.sort((a, b) => {
            if (a.completed_today !== b.completed_today) return a.completed_today ? 1 : -1;
            if ((a.sort_order ?? 1000) !== (b.sort_order ?? 1000)) return (a.sort_order ?? 1000) - (b.sort_order ?? 1000);
            if (a.is_overdue !== b.is_overdue) return a.is_overdue ? -1 : 1;
            return (a.effective_date || "9999-99-99").localeCompare(b.effective_date || "9999-99-99");
        });

        const weekendLabel = escapeHtml(prompts.weekend_planner_label || "Plan My Weekend");

        let html = `
            <div class="section-toolbar">
                <div class="filter-pills">
                    <button type="button" class="filter-pill ${houseFilter === "all" ? "active" : ""}" onclick="setHouseFilter('all')">All (${allHouse.length})</button>
                    <button type="button" class="filter-pill ${houseFilter === "urgent" ? "active" : ""}" onclick="setHouseFilter('urgent')">🔴 Critical / Code Red (${urgentCnt})</button>
                    <button type="button" class="filter-pill ${houseFilter === "overdue" ? "active" : ""}" onclick="setHouseFilter('overdue')">Overdue (${overdueCnt})</button>
                    <button type="button" class="filter-pill ${houseFilter === "soon" ? "active" : ""}" onclick="setHouseFilter('soon')">Due ≤ 7d (${dueSoonCnt})</button>
                    <button type="button" class="filter-pill ${houseFilter === "one_off" ? "active" : ""}" onclick="setHouseFilter('one_off')">One-off (${oneOffCnt})</button>
                </div>
                <button type="button" class="cta-planner-btn" onclick="openWeekendPlanner()">${prompts.has_weekend_plan ? "✏️" : "☀️"} ${weekendLabel}</button>
            </div>
        `;

        if (filtered.length === 0) {
            html += renderEmptyStarter(
                "No matching house tasks",
                "Add recurring chores (like cleaning toilets every 30 days) or one-off projects (like putting up decorations).",
                "house"
            );
        } else {
            html += `<div class="task-list" data-drop-zone="house">${filtered.map((t) => renderTaskCard(t, { draggable: true })).join("")}</div>`;
        }
        container.innerHTML = html;
    }

    function renderWorkView(container) {
        const projects = appState.projects || [];
        const prompts = appState.planner_prompts || {};
        const allWork = (appState.tasks || []).filter((t) => t.section === "work" && (t.status === "active" || t.status === "backlog"));

        let scoped = allWork;
        if (workProjectFilter !== "all") {
            scoped = scoped.filter((t) => t.project_id === workProjectFilter);
        }

        const sortWork = (a, b) => {
            if (a.completed_today !== b.completed_today) return a.completed_today ? 1 : -1;
            if ((a.sort_order ?? 1000) !== (b.sort_order ?? 1000)) return (a.sort_order ?? 1000) - (b.sort_order ?? 1000);
            if ((a.priority || 3) !== (b.priority || 3)) return (a.priority || 3) - (b.priority || 3);
            return (a.effective_date || "9999-99-99").localeCompare(b.effective_date || "9999-99-99");
        };

        const thisWeekTasks = scoped.filter((t) => t.status === "active").sort(sortWork);
        const backlogTasks = scoped.filter((t) => t.status === "backlog").sort(sortWork);

        const thisWeekMins = thisWeekTasks
            .filter((t) => !t.completed_today)
            .reduce((acc, t) => acc + Number(t.estimated_minutes || 0), 0);
        const backlogMins = backlogTasks.reduce((acc, t) => acc + Number(t.estimated_minutes || 0), 0);
        const weekPlannerLabel = escapeHtml(prompts.week_planner_label || "Plan My Week");

        let html = `
            <div class="section-toolbar">
                <div class="filter-pills">
                    <button type="button" class="filter-pill" onclick="openProjectModal()">+ Project</button>
                    <button type="button" class="filter-pill ${showBacklog ? "active" : ""}" onclick="toggleShowBacklog()">
                        ${showBacklog ? "Hide Backlog" : `Show Backlog (${backlogTasks.length})`}
                    </button>
                </div>
                <div class="filter-pills">
                    <button type="button" class="cta-planner-btn" onclick="openWeekReview()">🧾 Review Week</button>
                    <button type="button" class="cta-planner-btn" onclick="openWeekPlanner()">📅 ${weekPlannerLabel}</button>
                </div>
            </div>
            <div class="filter-pills" style="margin-bottom:0.85rem;">
                <button type="button" class="filter-pill ${workProjectFilter === "all" ? "active" : ""}" onclick="setWorkProject('all')">All Projects</button>
                ${projects.map((p) => `
                    <button type="button" class="filter-pill ${workProjectFilter === p.id ? "active" : ""}" onclick="setWorkProject('${p.id}')">
                        <span class="proj-dot" style="background:${escapeHtml(p.color)}"></span>
                        ${escapeHtml(p.name)}
                    </button>
                `).join("")}
            </div>
        `;

        if (scoped.length === 0) {
            html += renderEmptyStarter(
                "No work tasks yet",
                "Create project lists, set P1–P4 priorities, drag tasks to reorder, and estimate durations.",
                "work"
            );
            container.innerHTML = html;
            return;
        }

        html += `
            <div class="group-header">
                <div class="group-title"><span>📅</span> This Week (${thisWeekTasks.length})</div>
                <div class="group-count">⏱ ${formatMinutes(thisWeekMins)}</div>
            </div>
            <div class="task-list" data-drop-zone="work-active">
                ${thisWeekTasks.length > 0
                    ? thisWeekTasks.map((t) => renderTaskCard(t, { draggable: true })).join("")
                    : `<div class="hint-txt" style="padding:0.75rem;border:1px dashed var(--border-soft);border-radius:0.85rem;text-align:center;">Drag tasks up from Backlog or tap + to add work for this week.</div>`}
            </div>
        `;

        if (showBacklog) {
            html += `
                <div class="group-header" style="margin-top:1.35rem;">
                    <div class="group-title"><span>📥</span> Backlog (${backlogTasks.length})</div>
                    <div class="group-count">⏱ ${formatMinutes(backlogMins)}</div>
                </div>
                <div class="task-list" data-drop-zone="work-backlog">
                    ${backlogTasks.length > 0
                        ? backlogTasks.map((t) => renderTaskCard(t, { draggable: true })).join("")
                        : `<div class="hint-txt" style="padding:0.75rem;border:1px dashed var(--border-soft);border-radius:0.85rem;text-align:center;">Backlog is clear. Drag tasks here to defer them.</div>`}
                </div>
            `;
        }

        container.innerHTML = html;
    }

    async function loadStatsAndRender() {
        const container = document.getElementById("tab-content");
        container.innerHTML = `<div class="loading-state">Crunching your stats...</div>`;
        try {
            statsCache = await apiFetch("/tasks/api/stats");
            if (activeTab === "stats") renderStatsView(container);
        } catch (e) {
            container.innerHTML = `<div class="empty-state"><h3>Failed to load stats</h3><p>${escapeHtml(e.message)}</p></div>`;
        }
    }

    function renderStatsView(container) {
        if (!statsCache) {
            loadStatsAndRender();
            return;
        }
        const st = statsCache;
        const maxBar = Math.max(st.goal || 100, ...(st.bars_14d || []).map((b) => b.points || 0), 10);

        const hmCells = (st.heatmap || []).map((c) => {
            const cls = c.level > 0 ? `hm-l${c.level}` : "";
            return `<div class="hm-cell ${cls}" title="${c.date}: ${c.points} pts (${c.completed_count} tasks)"></div>`;
        }).join("");

        const barsHtml = (st.bars_14d || []).map((b) => {
            const hPct = Math.max(4, Math.round(((b.points || 0) / maxBar) * 100));
            const dayNum = b.date.slice(8);
            return `
                <div class="bar-col" title="${b.date}: ${b.points} pts">
                    <div class="bar-fill" style="height:${hPct}%"></div>
                    <span class="bar-day">${dayNum}</span>
                </div>
            `;
        }).join("");

        const habitRows = (st.habit_streaks || []).length > 0
            ? st.habit_streaks.map((h) => `
                <div class="habit-streak-row">
                    <span>${escapeHtml(h.title)}</span>
                    <span class="badge badge-streak">🔥 ${h.streak}d (best ${h.best_streak}d · ${h.total_completions}×)</span>
                </div>
            `).join("")
            : `<p class="hint-txt">Complete habits to build per-habit streak history.</p>`;

        container.innerHTML = `
            <div class="stats-grid-cards">
                <div class="stat-kpi">
                    <div class="stat-kpi-label">Active Streak</div>
                    <div class="stat-kpi-val">🔥 ${st.active_streak}d</div>
                </div>
                <div class="stat-kpi">
                    <div class="stat-kpi-label">Best Streak</div>
                    <div class="stat-kpi-val">🏆 ${st.best_streak}d</div>
                </div>
                <div class="stat-kpi">
                    <div class="stat-kpi-label">Last 7 Days</div>
                    <div class="stat-kpi-val">${st.points_7d} pts</div>
                </div>
                <div class="stat-kpi">
                    <div class="stat-kpi-label">Last 30 Days</div>
                    <div class="stat-kpi-val">${st.points_30d} pts</div>
                </div>
            </div>

            <div class="stat-panel">
                <h3>12-Week Consistency Heatmap</h3>
                <div class="heatmap-scroll">
                    <div class="heatmap-grid">${hmCells}</div>
                </div>
            </div>

            <div class="stat-panel">
                <h3>14-Day Points Earned (Goal: ${st.goal} pts/day)</h3>
                <div class="bars-14d">${barsHtml}</div>
            </div>

            <div class="stat-panel">
                <h3>Completions by Section (Last 7d / 30d)</h3>
                <div class="filter-pills">
                    <span class="badge">🔁 Habits: ${st.section_7d.habits} / ${st.section_30d.habits}</span>
                    <span class="badge">🏡 House: ${st.section_7d.house} / ${st.section_30d.house}</span>
                    <span class="badge">💼 Work: ${st.section_7d.work} / ${st.section_30d.work}</span>
                </div>
            </div>

            <div class="stat-panel">
                <h3>Top Habit Streaks</h3>
                <div class="habit-streak-list">${habitRows}</div>
            </div>
        `;
    }

    // Actions
    window.setHouseFilter = (f) => { houseFilter = f; renderActiveTab(); };
    window.toggleShowBacklog = () => { showBacklog = !showBacklog; renderActiveTab(); };
    window.setWorkProject = (p) => { workProjectFilter = p; renderActiveTab(); };
    window.toggleCompletedTray = () => { completedTrayOpen = !completedTrayOpen; renderActiveTab(); };
    window.toggleDismissedTray = () => { dismissedTrayOpen = !dismissedTrayOpen; renderActiveTab(); };
    window.toggleSubtaskDrawer = (tid) => {
        if (expandedSubtasks.has(tid)) expandedSubtasks.delete(tid);
        else expandedSubtasks.add(tid);
        renderActiveTab();
    };

    window.handleDismissToday = async function (taskId, undo = false) {
        try {
            const res = await apiFetch(`/tasks/api/tasks/${taskId}/dismiss`, {
                method: "POST",
                body: { undo: !!undo },
            });
            appState = res.state;
            renderAll();
            if (window.refreshCompanion) window.refreshCompanion();
            showToast(undo ? "Restored to Today" : "Marked Not Today");
        } catch (e) {
            showToast(e.message);
        }
    };

    window.handleCheckTap = async function (taskId, delta) {
        try {
            const res = await apiFetch(`/tasks/api/tasks/${taskId}/complete`, {
                method: "POST",
                body: { delta },
            });
            appState = res.state;
            renderAll();
            if (window.refreshCompanion) window.refreshCompanion();
            if (res.celebrate) {
                playChime(true);
                launchConfetti();
                showToast(res.celebrate === "all_today" ? "🎉 100% of Today completed!" : "🔥 Daily Points Goal reached!");
            } else if (delta > 0) {
                playChime(false);
                if (res.points_delta > 0) showToast(`+${res.points_delta} pts`);
            }
        } catch (e) {
            showToast(e.message);
        }
    };

    window.toggleSubtaskDone = async function (taskId, subId) {
        try {
            const res = await apiFetch(`/tasks/api/tasks/${taskId}/subtasks/${subId}/toggle`, { method: "POST" });
            appState = res.state;
            renderAll();
        } catch (e) {
            showToast(e.message);
        }
    };

    // Modals
    window.closeModal = function (id) {
        document.getElementById(id).classList.add("hidden");
    };

    function populateProjectDropdown(selectedId) {
        const sel = document.getElementById("tf-project");
        const projs = (appState && appState.projects) || [];
        sel.innerHTML = `<option value="">No Project</option>` + projs.map((p) =>
            `<option value="${p.id}" ${p.id === selectedId ? "selected" : ""}>${escapeHtml(p.name)}</option>`
        ).join("");
    }

    window.onTaskSectionChange = function () {
        const sec = document.getElementById("tf-section").value;
        document.getElementById("tf-tod-wrap").classList.toggle("hidden", sec !== "habits");
        document.getElementById("tf-project-wrap").classList.toggle("hidden", sec !== "work");
        document.getElementById("tf-backlog-wrap").classList.toggle("hidden", sec !== "work");

        // Helpful defaults when creating a new task
        if (!document.getElementById("tf-id").value) {
            document.getElementById("tf-miss").value = sec === "habits" ? "reset_streak" : "rollover";
            document.getElementById("tf-weekend-pref").checked = sec === "house";
        }
    };

    window.onScheduleTypeChange = function () {
        const st = document.getElementById("tf-schedule").value;
        document.getElementById("sched-daily-opts").classList.toggle("hidden", st !== "daily");
        document.getElementById("sched-weekly-opts").classList.toggle("hidden", st !== "weekly_target");
        document.getElementById("sched-interval-opts").classList.toggle("hidden", st !== "after_completion" && st !== "fixed_interval");
        document.getElementById("sched-weekdays-opts").classList.toggle("hidden", st !== "weekdays");
        document.getElementById("sched-monthly-opts").classList.toggle("hidden", st !== "monthly");
        document.getElementById("sched-yearly-opts").classList.toggle("hidden", st !== "yearly");
    };

    window.toggleWeekdayBtn = (btn) => btn.classList.toggle("active");
    window.setQuickEst = (val, unit) => {
        document.getElementById("tf-est-val").value = val;
        document.getElementById("tf-est-unit").value = unit || "hours";
    };

    function renderDraftSubtasks() {
        const list = document.getElementById("tf-subtasks-list");
        list.innerHTML = draftSubtasks.map((s, idx) => `
            <div class="subtask-draft-row">
                <span>${escapeHtml(s.title)}</span>
                <button type="button" class="mini-act-btn" onclick="removeDraftSubtask(${idx})">✕</button>
            </div>
        `).join("");
    }

    window.addDraftSubtask = function () {
        const inp = document.getElementById("tf-new-subtask");
        const val = inp.value.trim();
        if (!val) return;
        draftSubtasks.push({ title: val, done: false });
        inp.value = "";
        renderDraftSubtasks();
    };

    window.removeDraftSubtask = function (idx) {
        draftSubtasks.splice(idx, 1);
        renderDraftSubtasks();
    };

    window.openTaskModal = function (taskId = null, defaultSection = null) {
        const t = taskId ? (appState.tasks || []).find((x) => x.id === taskId) : null;
        document.getElementById("task-modal-title").textContent = t ? "Edit Task" : "New Task";
        document.getElementById("tf-id").value = t ? t.id : "";
        document.getElementById("tf-title").value = t ? t.title : "";
        document.getElementById("tf-ai-rationale").classList.add("hidden");
        document.getElementById("tf-delete-btn").classList.toggle("hidden", !t);

        const sec = t ? t.section : (defaultSection || (["habits", "house", "work"].includes(activeTab) ? activeTab : "habits"));
        document.getElementById("tf-section").value = sec;
        populateProjectDropdown(t ? t.project_id : (workProjectFilter !== "all" ? workProjectFilter : ""));

        document.getElementById("tf-time-of-day").value = t ? (t.time_of_day || "anytime") : "anytime";
        document.getElementById("tf-priority").value = t ? String(t.priority || 3) : "3";
        const estParts = splitMinutesForInput(t ? t.estimated_minutes : null, t ? t.estimated_unit : null);
        document.getElementById("tf-est-val").value = estParts.val;
        document.getElementById("tf-est-unit").value = estParts.unit;
        document.getElementById("tf-points").value = t ? t.points : "";
        document.getElementById("tf-schedule").value = t ? t.schedule_type : (sec === "habits" ? "daily" : "one_off");
        document.getElementById("tf-tpd").value = t ? (t.times_per_day || 1) : 1;
        document.getElementById("tf-weekly-target").value = t ? (t.weekly_target || 1) : 1;
        document.getElementById("tf-ival").value = t ? (t.interval_value || 30) : 30;
        document.getElementById("tf-iunit").value = t ? (t.interval_unit || "days") : "days";
        document.getElementById("tf-month-day").value = t ? (t.month_day || 1) : 1;
        document.getElementById("tf-yearly-month").value = t ? (t.yearly_month || 1) : 1;
        document.getElementById("tf-yearly-day").value = t ? (t.yearly_day || 1) : 1;
        document.getElementById("tf-due").value = t && t.due_date ? t.due_date : "";
        document.getElementById("tf-miss").value = t ? (t.miss_behavior || "reset_streak") : (sec === "habits" ? "reset_streak" : "rollover");
        document.getElementById("tf-weekend-pref").checked = t ? !!t.weekend_preferred : (sec === "house");
        document.getElementById("tf-outdoor").checked = t ? !!t.outdoor : false;
        document.getElementById("tf-backlog").checked = t ? t.status === "backlog" : false;
        document.getElementById("tf-notes").value = t ? (t.notes || "") : "";

        const activeWds = new Set(t && Array.isArray(t.weekdays) ? t.weekdays : []);
        document.querySelectorAll("#tf-weekdays .wd-pill").forEach((btn) => {
            btn.classList.toggle("active", activeWds.has(Number(btn.dataset.wd)));
        });

        draftSubtasks = t && Array.isArray(t.subtasks) ? t.subtasks.map((s) => Object.assign({}, s)) : [];
        renderDraftSubtasks();

        onTaskSectionChange();
        onScheduleTypeChange();
        document.getElementById("task-modal").classList.remove("hidden");
        setTimeout(() => document.getElementById("tf-title").focus(), 40);
    };

    window.runAiSuggestTask = async function () {
        const title = document.getElementById("tf-title").value.trim();
        if (!title) {
            showToast("Type a task name first");
            return;
        }
        const btn = document.getElementById("tf-ai-btn");
        btn.disabled = true;
        btn.textContent = "✨ Thinking...";
        try {
            const res = await apiFetch("/tasks/api/ai/suggest-task", {
                method: "POST",
                body: {
                    title,
                    section: document.getElementById("tf-section").value,
                    notes: document.getElementById("tf-notes").value,
                },
            });
            document.getElementById("tf-section").value = res.section || "work";
            onTaskSectionChange();
            document.getElementById("tf-schedule").value = res.schedule_type || "one_off";
            onScheduleTypeChange();
            document.getElementById("tf-tpd").value = res.times_per_day || 1;
            document.getElementById("tf-ival").value = res.interval_value || 30;
            document.getElementById("tf-iunit").value = res.interval_unit || "days";
            const estParts = splitMinutesForInput(res.estimated_minutes, res.estimated_unit);
            document.getElementById("tf-est-val").value = estParts.val;
            document.getElementById("tf-est-unit").value = estParts.unit;
            document.getElementById("tf-priority").value = String(res.priority || 3);
            document.getElementById("tf-points").value = res.points || "";
            document.getElementById("tf-miss").value = res.miss_behavior || "rollover";
            document.getElementById("tf-weekend-pref").checked = !!res.weekend_preferred;
            document.getElementById("tf-outdoor").checked = !!res.outdoor;

            const wds = new Set(res.weekdays || []);
            document.querySelectorAll("#tf-weekdays .wd-pill").forEach((b) => {
                b.classList.toggle("active", wds.has(Number(b.dataset.wd)));
            });

            if (Array.isArray(res.subtasks) && res.subtasks.length > 0 && draftSubtasks.length === 0) {
                draftSubtasks = res.subtasks.map((st) => ({ title: st, done: false }));
                renderDraftSubtasks();
            }

            const rat = document.getElementById("tf-ai-rationale");
            rat.textContent = (res.ai_powered ? "✨ AI Suggestion: " : "💡 Smart Suggestion: ") + (res.rationale || "");
            rat.classList.remove("hidden");
        } catch (e) {
            showToast(e.message);
        } finally {
            btn.disabled = false;
            btn.textContent = "✨ AI Suggest";
        }
    };

    window.saveTaskForm = async function (ev) {
        ev.preventDefault();
        const taskId = document.getElementById("tf-id").value;
        const sec = document.getElementById("tf-section").value;
        const weekdays = Array.from(document.querySelectorAll("#tf-weekdays .wd-pill.active"))
            .map((b) => Number(b.dataset.wd));

        const estRaw = document.getElementById("tf-est-val").value;
        const estUnit = document.getElementById("tf-est-unit").value;
        const unitMultiplier = estUnit === "days" ? 480 : estUnit === "hours" ? 60 : 1;
        const estMinutes = estRaw ? Math.max(1, Math.round(Number(estRaw) * unitMultiplier)) : null;

        const payload = {
            title: document.getElementById("tf-title").value.trim(),
            section: sec,
            project_id: sec === "work" ? (document.getElementById("tf-project").value || null) : null,
            time_of_day: document.getElementById("tf-time-of-day").value,
            priority: Number(document.getElementById("tf-priority").value),
            estimated_minutes: estMinutes,
            estimated_unit: estUnit,
            points: document.getElementById("tf-points").value ? Number(document.getElementById("tf-points").value) : null,
            schedule_type: document.getElementById("tf-schedule").value,
            times_per_day: Number(document.getElementById("tf-tpd").value || 1),
            weekly_target: Number(document.getElementById("tf-weekly-target").value || 1),
            interval_value: Number(document.getElementById("tf-ival").value || 1),
            interval_unit: document.getElementById("tf-iunit").value,
            weekdays,
            month_day: Number(document.getElementById("tf-month-day").value || 1),
            yearly_month: Number(document.getElementById("tf-yearly-month").value || 1),
            yearly_day: Number(document.getElementById("tf-yearly-day").value || 1),
            due_date: document.getElementById("tf-due").value || null,
            miss_behavior: document.getElementById("tf-miss").value,
            weekend_preferred: document.getElementById("tf-weekend-pref").checked,
            outdoor: document.getElementById("tf-outdoor").checked,
            status: (sec === "work" && document.getElementById("tf-backlog").checked) ? "backlog" : "active",
            subtasks: draftSubtasks,
            notes: document.getElementById("tf-notes").value.trim(),
        };

        try {
            const url = taskId ? `/tasks/api/tasks/${taskId}` : "/tasks/api/tasks";
            const method = taskId ? "PUT" : "POST";
            const res = await apiFetch(url, { method, body: payload });
            appState = res.state;
            closeModal("task-modal");
            renderAll();
            if (window.refreshCompanion) window.refreshCompanion();
            showToast(taskId ? "Task updated" : "Task added");
        } catch (e) {
            showToast(e.message);
        }
    };

    window.deleteTaskFromModal = async function () {
        const taskId = document.getElementById("tf-id").value;
        if (!taskId) return;
        try {
            const res = await apiFetch(`/tasks/api/tasks/${taskId}`, { method: "DELETE" });
            appState = res.state;
            closeModal("task-modal");
            renderAll();
            if (window.refreshCompanion) window.refreshCompanion();
            showToast("Task deleted");
        } catch (e) {
            showToast(e.message);
        }
    };

    // Push / Snooze Modal
    window.openPushModal = function (taskId) {
        const t = (appState.tasks || []).find((x) => x.id === taskId);
        if (!t) return;
        pushTargetTaskId = taskId;
        document.getElementById("push-task-name").textContent = t.title;
        document.getElementById("push-backlog-btn").classList.toggle("hidden", t.section !== "work");
        document.getElementById("push-skip-btn").classList.toggle("hidden", t.schedule_type === "one_off");
        document.getElementById("push-custom-date").value = t.due_date || appState.today;
        document.getElementById("push-modal").classList.remove("hidden");
    };

    window.executePush = async function (target) {
        if (!pushTargetTaskId) return;
        try {
            const res = await apiFetch(`/tasks/api/tasks/${pushTargetTaskId}/push`, {
                method: "POST",
                body: { target },
            });
            appState = res.state;
            closeModal("push-modal");
            renderAll();
            if (window.refreshCompanion) window.refreshCompanion();
            showToast("Task rescheduled");
        } catch (e) {
            showToast(e.message);
        }
    };

    window.executeCustomDatePush = function () {
        const val = document.getElementById("push-custom-date").value;
        if (val) executePush(val);
    };

    // Weekend Planner Modal
    window.openWeekendPlanner = async function () {
        const prompts = (appState && appState.planner_prompts) || {};
        const titleEl = document.getElementById("weekend-modal-title");
        if (titleEl) {
            titleEl.textContent = prompts.has_weekend_plan ? "✏️ Review / Edit Weekend Plan" : "☀️ Plan My Weekend";
        }
        document.getElementById("weekend-modal").classList.remove("hidden");
        const body = document.getElementById("weekend-modal-body");
        body.innerHTML = `<div class="loading-state">Loading weekend weather &amp; chores...</div>`;
        weekendSummaryText = "";
        try {
            weekendPlannerData = await apiFetch("/tasks/api/weekend-planner");
            weekendAssignments = {};
            const sat = weekendPlannerData.sat_date;
            const sun = weekendPlannerData.sun_date;
            (weekendPlannerData.candidates || []).forEach((c) => {
                if (c.planned_day === sat) weekendAssignments[c.id] = "sat";
                else if (c.planned_day === sun) weekendAssignments[c.id] = "sun";
                else weekendAssignments[c.id] = "unplanned";
            });
            renderWeekendPlannerBody();
        } catch (e) {
            body.innerHTML = `<div class="empty-state"><p>${escapeHtml(e.message)}</p></div>`;
        }
    };

    window.updateWeekendCapHours = function (dayKey, val) {
        if (!weekendPlannerData) return;
        const hrs = Math.max(0.5, Math.min(16, Number(val || 0)));
        if (dayKey === "sat") weekendPlannerData.sat_hours = hrs;
        else weekendPlannerData.sun_hours = hrs;
        renderWeekendPlannerBody();
    };

    function renderWeekendPlannerBody() {
        const d = weekendPlannerData;
        const body = document.getElementById("weekend-modal-body");
        const w = d.weather || {};
        const satW = w.saturday;
        const sunW = w.sunday;

        const satHours = Number(d.sat_hours ?? 8.0);
        const sunHours = Number(d.sun_hours ?? 4.0);
        const satCap = Math.round(satHours * 60);
        const sunCap = Math.round(sunHours * 60);
        let satUsed = 0;
        let sunUsed = 0;
        (d.candidates || []).forEach((c) => {
            const mins = Number(c.estimated_minutes || 30);
            if (weekendAssignments[c.id] === "sat") satUsed += mins;
            else if (weekendAssignments[c.id] === "sun") sunUsed += mins;
        });

        const renderWeatherCard = (label, dateStr, info) => {
            if (!info) {
                return `
                    <div class="weather-card">
                        <div class="weather-card-head"><span>${label} (${formatDisplayDate(dateStr)})</span><span>🌤️</span></div>
                        <div class="weather-sub">${escapeHtml(w.reason || "Forecast unavailable")}</div>
                    </div>
                `;
            }
            return `
                <div class="weather-card">
                    <div class="weather-card-head">
                        <span>${label} (${formatDisplayDate(dateStr)})</span>
                        <span>${info.icon} ${escapeHtml(info.condition)}</span>
                    </div>
                    <div class="weather-temp">${info.high_f ?? "—"}° / ${info.low_f ?? "—"}°F</div>
                    <div class="weather-sub">Rain: ${info.precip_pct}% · Wind: ${info.wind_mph ?? "—"} mph · ${info.outdoor_friendly ? "Good for outdoor work" : "Better for indoor chores"}</div>
                </div>
            `;
        };

        const rowsHtml = (d.candidates || []).length > 0
            ? d.candidates.map((c) => {
                const choice = weekendAssignments[c.id] || "unplanned";
                return `
                    <div class="planner-row">
                        <div class="planner-row-info">
                            <div class="planner-row-title">${escapeHtml(c.title)}</div>
                            <div class="task-meta" style="margin-top:0.2rem;">
                                ${c.urgency ? renderUrgencyChip(c.urgency) : ""}
                                ${c.is_overdue ? `<span class="badge badge-overdue">Overdue ${c.days_overdue}d</span>` : ""}
                                <span class="badge">⏱ ${c.estimated_minutes ? formatTaskEstimate(c) : "30m"}</span>
                                ${c.outdoor ? `<span class="badge">☀️ Outdoor</span>` : ""}
                            </div>
                        </div>
                        <div class="planner-seg">
                            <button type="button" class="seg-btn ${choice === "sat" ? "active" : ""}" onclick="setWeekendAssign('${c.id}', 'sat')">Sat</button>
                            <button type="button" class="seg-btn ${choice === "sun" ? "active-blue" : ""}" onclick="setWeekendAssign('${c.id}', 'sun')">Sun</button>
                            <button type="button" class="seg-btn ${choice === "next_weekend" ? "active-amber" : ""}" onclick="setWeekendAssign('${c.id}', 'next_weekend')">Next Wknd</button>
                        </div>
                    </div>
                `;
            }).join("")
            : `<p class="hint-txt">No house chores due or upcoming right now.</p>`;

        body.innerHTML = `
            <div class="weather-cards">
                ${renderWeatherCard("Saturday", d.sat_date, satW)}
                ${renderWeatherCard("Sunday", d.sun_date, sunW)}
            </div>

            <div class="form-grid-2">
                <div>
                    <div class="cap-adjust-box">
                        <span style="font-size:0.78rem;font-weight:600;">Sat: ${formatMinutes(satUsed)} / ${satHours}h</span>
                        <label class="cap-adjust-input">Max <input type="number" min="0.5" max="16" step="0.5" value="${satHours}" onchange="updateWeekendCapHours('sat', this.value)"> h</label>
                    </div>
                    <div class="budget-track"><div class="budget-fill ${satUsed > satCap ? "over" : ""}" style="width:${Math.min(100, Math.round((satUsed / Math.max(1, satCap)) * 100))}%"></div></div>
                </div>
                <div>
                    <div class="cap-adjust-box">
                        <span style="font-size:0.78rem;font-weight:600;">Sun: ${formatMinutes(sunUsed)} / ${sunHours}h</span>
                        <label class="cap-adjust-input">Max <input type="number" min="0.5" max="16" step="0.5" value="${sunHours}" onchange="updateWeekendCapHours('sun', this.value)"> h</label>
                    </div>
                    <div class="budget-track"><div class="budget-fill ${sunUsed > sunCap ? "over" : ""}" style="width:${Math.min(100, Math.round((sunUsed / Math.max(1, sunCap)) * 100))}%"></div></div>
                </div>
            </div>

            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;">
                <button type="button" class="ai-btn" id="ai-weekend-btn" onclick="runAiWeekendPlan()">✨ AI Suggest Weekend Plan</button>
                <span class="hint-txt">${weekendSummaryText ? escapeHtml(weekendSummaryText) : "Tap Sat / Sun / Next Wknd to build your plan"}</span>
            </div>

            <div class="task-list">${rowsHtml}</div>

            <div class="modal-footer">
                <div class="modal-footer-right">
                    <button type="button" class="btn-secondary" onclick="closeModal('weekend-modal')">Cancel</button>
                    <button type="button" class="btn-primary" onclick="saveWeekendPlan()">Save Weekend Plan</button>
                </div>
            </div>
        `;
    }

    window.setWeekendAssign = function (tid, choice) {
        weekendAssignments[tid] = weekendAssignments[tid] === choice ? "unplanned" : choice;
        renderWeekendPlannerBody();
    };

    window.runAiWeekendPlan = async function () {
        const btn = document.getElementById("ai-weekend-btn");
        if (btn) { btn.disabled = true; btn.textContent = "✨ Planning..."; }
        try {
            const res = await apiFetch("/tasks/api/ai/suggest-weekend", { method: "POST" });
            (res.saturday || []).forEach((id) => { weekendAssignments[id] = "sat"; });
            (res.sunday || []).forEach((id) => { weekendAssignments[id] = "sun"; });
            (res.next_weekend || []).forEach((id) => { weekendAssignments[id] = "next_weekend"; });
            weekendSummaryText = res.summary || "";
            renderWeekendPlannerBody();
        } catch (e) {
            showToast(e.message);
        }
    };

    window.saveWeekendPlan = async function () {
        try {
            const res = await apiFetch("/tasks/api/weekend-planner/apply", {
                method: "POST",
                body: {
                    assignments: weekendAssignments,
                    sat_hours: weekendPlannerData ? weekendPlannerData.sat_hours : 8.0,
                    sun_hours: weekendPlannerData ? weekendPlannerData.sun_hours : 4.0,
                },
            });
            appState = res.state;
            closeModal("weekend-modal");
            renderAll();
            if (window.refreshCompanion) window.refreshCompanion();
            showToast(`Weekend plan saved (${res.updated} tasks updated)`);
        } catch (e) {
            showToast(e.message);
        }
    };

    // Work Week Planner Modal
    window.openWeekPlanner = function () {
        const prompts = (appState && appState.planner_prompts) || {};
        const titleEl = document.getElementById("week-modal-title");
        if (titleEl) {
            titleEl.textContent = `📅 ${prompts.week_planner_label || "Plan My Week"} (Work)`;
        }
        const workTasks = (appState.tasks || []).filter(
            (t) => t.section === "work" && (t.status === "active" || t.status === "backlog") && !t.completed_today
        );
        weekPlanDraft = {};
        workTasks.forEach((t) => {
            weekPlanDraft[t.id] = { status: t.status, priority: t.priority || 3 };
        });
        weekPlanSummaryText = "";
        document.getElementById("week-modal").classList.remove("hidden");
        renderWeekPlannerBody();
    };

    function renderWeekPlannerBody() {
        const body = document.getElementById("week-modal-body");
        const workTasks = (appState.tasks || [])
            .filter((t) => t.section === "work" && (t.status === "active" || t.status === "backlog") && !t.completed_today)
            .sort((a, b) => (weekPlanDraft[a.id]?.priority || 3) - (weekPlanDraft[b.id]?.priority || 3));

        const capMins = Math.round(Number((appState.settings || {}).work_week_hours || 25) * 60);
        const activeMins = workTasks.reduce((acc, t) => {
            return weekPlanDraft[t.id]?.status === "active" ? acc + Number(t.estimated_minutes || 30) : acc;
        }, 0);

        const rowsHtml = workTasks.length > 0
            ? workTasks.map((t) => {
                const draft = weekPlanDraft[t.id] || { status: t.status, priority: t.priority || 3 };
                const proj = getProjectById(t.project_id);
                return `
                    <div class="planner-row">
                        <div class="planner-row-info">
                            <div class="planner-row-title">${escapeHtml(t.title)}</div>
                            <div class="task-meta" style="margin-top:0.2rem;">
                                ${proj ? `<span class="badge"><span class="proj-dot" style="background:${escapeHtml(proj.color)}"></span>${escapeHtml(proj.name)}</span>` : ""}
                                <span class="badge">⏱ ${t.estimated_minutes ? formatTaskEstimate(t) : "30m"}</span>
                            </div>
                        </div>
                        <div style="display:flex;align-items:center;gap:0.4rem;">
                            <select style="width:auto;padding:0.28rem 0.45rem;font-size:0.78rem;" onchange="setWeekPriority('${t.id}', this.value)">
                                <option value="1" ${draft.priority === 1 ? "selected" : ""}>P1</option>
                                <option value="2" ${draft.priority === 2 ? "selected" : ""}>P2</option>
                                <option value="3" ${draft.priority === 3 ? "selected" : ""}>P3</option>
                                <option value="4" ${draft.priority === 4 ? "selected" : ""}>P4</option>
                            </select>
                            <div class="planner-seg">
                                <button type="button" class="seg-btn ${draft.status === "active" ? "active" : ""}" onclick="setWeekStatus('${t.id}', 'active')">This Week</button>
                                <button type="button" class="seg-btn ${draft.status === "backlog" ? "active-amber" : ""}" onclick="setWeekStatus('${t.id}', 'backlog')">Backlog</button>
                            </div>
                        </div>
                    </div>
                `;
            }).join("")
            : `<p class="hint-txt">No work tasks yet. Add work tasks to prioritize your week.</p>`;

        body.innerHTML = `
            <div>
                <div class="budget-bar-row"><span>This Week Planned Load</span><span>${formatMinutes(activeMins)} / ${formatMinutes(capMins)}</span></div>
                <div class="budget-track"><div class="budget-fill ${activeMins > capMins ? "over" : ""}" style="width:${Math.min(100, Math.round((activeMins / Math.max(1, capMins)) * 100))}%"></div></div>
            </div>

            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;">
                <button type="button" class="ai-btn" id="ai-week-btn" onclick="runAiWeekPlan()">✨ AI Triage Week</button>
                <span class="hint-txt">${weekPlanSummaryText ? escapeHtml(weekPlanSummaryText) : "Keep top priorities active, push overflow to Backlog"}</span>
            </div>

            <div class="task-list">${rowsHtml}</div>

            <div class="modal-footer">
                <div class="modal-footer-right">
                    <button type="button" class="btn-secondary" onclick="closeModal('week-modal')">Cancel</button>
                    <button type="button" class="btn-primary" onclick="saveWeekPlan()">Save Week Plan</button>
                </div>
            </div>
        `;
    }

    window.setWeekStatus = (tid, st) => {
        if (weekPlanDraft[tid]) weekPlanDraft[tid].status = st;
        renderWeekPlannerBody();
    };
    window.setWeekPriority = (tid, p) => {
        if (weekPlanDraft[tid]) weekPlanDraft[tid].priority = Number(p);
    };

    window.runAiWeekPlan = async function () {
        const btn = document.getElementById("ai-week-btn");
        if (btn) { btn.disabled = true; btn.textContent = "✨ Triaging..."; }
        try {
            const res = await apiFetch("/tasks/api/ai/suggest-week", { method: "POST" });
            (res.this_week || []).forEach((id) => { if (weekPlanDraft[id]) weekPlanDraft[id].status = "active"; });
            (res.backlog || []).forEach((id) => { if (weekPlanDraft[id]) weekPlanDraft[id].status = "backlog"; });
            weekPlanSummaryText = res.summary || "";
            renderWeekPlannerBody();
        } catch (e) {
            showToast(e.message);
        }
    };

    window.saveWeekPlan = async function () {
        const items = Object.entries(weekPlanDraft).map(([id, cfg]) => ({
            id,
            status: cfg.status,
            priority: cfg.priority,
        }));
        try {
            const res = await apiFetch("/tasks/api/week-planner/apply", {
                method: "POST",
                body: { items },
            });
            appState = res.state;
            closeModal("week-modal");
            renderAll();
            showToast(`Week plan saved (${res.updated} tasks updated)`);
        } catch (e) {
            showToast(e.message);
        }
    };

    // Review Week Modal
    window.openWeekReview = async function () {
        document.getElementById("review-modal").classList.remove("hidden");
        const body = document.getElementById("review-modal-body");
        body.innerHTML = `<div class="loading-state">Crunching your week...</div>`;
        try {
            const rev = await apiFetch("/tasks/api/week-review");
            renderWeekReviewBody(rev);
        } catch (e) {
            body.innerHTML = `<div class="empty-state"><p>${escapeHtml(e.message)}</p></div>`;
        }
    };

    function renderWeekReviewBody(rev) {
        const body = document.getElementById("review-modal-body");
        const doneList = rev.completed_tasks || [];
        const unfinished = rev.unfinished_work || [];
        const prompts = (appState && appState.planner_prompts) || {};
        const nextLabel = escapeHtml(prompts.week_planner_label || "Plan Next Week");

        const doneHtml = doneList.length > 0
            ? doneList.map((item) => `
                <div class="review-done-row">
                    <span>✓ ${escapeHtml(item.title)}</span>
                    <span class="badge badge-pts">${escapeHtml(item.section)} · +${item.points} pts</span>
                </div>
            `).join("")
            : `<p class="hint-txt">No completions logged yet this week.</p>`;

        const unfinishedHtml = unfinished.length > 0
            ? unfinished.map((t) => `
                <div class="planner-row">
                    <div class="planner-row-info">
                        <div class="planner-row-title">${escapeHtml(t.title)}</div>
                        <div class="task-meta" style="margin-top:0.2rem;">
                            <span class="badge badge-p${t.priority || 3}">P${t.priority || 3}</span>
                            ${t.estimated_minutes ? `<span class="badge">⏱ ${formatTaskEstimate(t)}</span>` : ""}
                        </div>
                    </div>
                    <button type="button" class="btn-secondary" style="padding:0.35rem 0.7rem;font-size:0.78rem;" onclick="reviewPushToBacklog('${t.id}')">
                        📥 Move to Backlog
                    </button>
                </div>
            `).join("")
            : `<p class="hint-txt">Zero unfinished active work tasks — clean slate!</p>`;

        body.innerHTML = `
            <div class="hint-txt">${formatDisplayDate(rev.week_start)} – ${formatDisplayDate(rev.week_end)}</div>
            <div class="review-kpi-row">
                <div class="stat-kpi">
                    <div class="stat-kpi-label">Week Points</div>
                    <div class="stat-kpi-val">${rev.points_week || 0}</div>
                </div>
                <div class="stat-kpi">
                    <div class="stat-kpi-label">Tasks Done</div>
                    <div class="stat-kpi-val">${rev.total_completed || 0}</div>
                </div>
                <div class="stat-kpi">
                    <div class="stat-kpi-label">Work Knocked Out</div>
                    <div class="stat-kpi-val">${formatMinutes(rev.work_minutes_done || 0)}</div>
                </div>
                <div class="stat-kpi">
                    <div class="stat-kpi-label">Active Streak</div>
                    <div class="stat-kpi-val">🔥 ${rev.streak || 0}d</div>
                </div>
            </div>

            <div class="review-section-title">✅ Completed This Week (${doneList.length})</div>
            <div class="task-list">${doneHtml}</div>

            <div class="review-section-title">💼 Still Active in Work (${unfinished.length})</div>
            <div class="task-list">${unfinishedHtml}</div>

            <div class="modal-footer">
                <div class="modal-footer-right">
                    <button type="button" class="btn-secondary" onclick="closeModal('review-modal')">Close</button>
                    <button type="button" class="btn-primary" onclick="closeModal('review-modal');openWeekPlanner();">📅 ${nextLabel} →</button>
                </div>
            </div>
        `;
    }

    window.reviewPushToBacklog = async function (taskId) {
        try {
            const res = await apiFetch(`/tasks/api/tasks/${taskId}/push`, {
                method: "POST",
                body: { target: "backlog" },
            });
            appState = res.state;
            renderAll();
            await openWeekReview();
            showToast("Moved to Backlog");
        } catch (e) {
            showToast(e.message);
        }
    };

    // Cross-Device Pointer Drag & Drop for Task Prioritization
    let dragState = null;

    function initDragAndDrop() {
        document.addEventListener("pointerdown", (e) => {
            const handle = e.target.closest(".drag-handle");
            if (!handle) return;
            const card = handle.closest(".task-card");
            const originList = card && card.closest(".task-list[data-drop-zone]");
            if (!card || !originList) return;

            e.preventDefault();
            const startZone = originList.dataset.dropZone;
            dragState = {
                card,
                taskId: card.dataset.taskId,
                originList,
                startZone,
                initialOrder: getListSignature(),
            };
            card.classList.add("dragging");
            document.body.style.userSelect = "none";
        });

        document.addEventListener("pointermove", (e) => {
            if (!dragState) return;
            e.preventDefault();

            const elBelow = document.elementFromPoint(e.clientX, e.clientY);
            const hoverList = elBelow && elBelow.closest(".task-list[data-drop-zone]");
            document.querySelectorAll(".task-list.drag-over-zone").forEach((l) => l.classList.remove("drag-over-zone"));

            if (hoverList && isCompatibleZone(dragState.startZone, hoverList.dataset.dropZone)) {
                hoverList.classList.add("drag-over-zone");
                const afterEl = getDragAfterElement(hoverList, e.clientY, dragState.card);
                if (afterEl == null) {
                    hoverList.appendChild(dragState.card);
                } else {
                    hoverList.insertBefore(dragState.card, afterEl);
                }
            }
        }, { passive: false });

        const finishDrag = async () => {
            if (!dragState) return;
            const { card, taskId, startZone } = dragState;
            dragState = null;
            card.classList.remove("dragging");
            document.body.style.userSelect = "";
            document.querySelectorAll(".task-list.drag-over-zone").forEach((l) => l.classList.remove("drag-over-zone"));

            const finalList = card.closest(".task-list[data-drop-zone]");
            const endZone = finalList ? finalList.dataset.dropZone : startZone;

            // Collect ordered IDs from relevant drop zones in DOM order
            const zonesToCollect = startZone.startsWith("work-")
                ? ["work-active", "work-backlog"]
                : [startZone];

            const orderedIds = [];
            zonesToCollect.forEach((z) => {
                const listEl = document.querySelector(`.task-list[data-drop-zone="${z}"]`);
                if (!listEl) return;
                listEl.querySelectorAll(".task-card[data-task-id]").forEach((c) => {
                    orderedIds.push(c.dataset.taskId);
                });
            });

            if (orderedIds.length === 0) return;

            const statusOverrides = {};
            if (startZone !== endZone) {
                if (endZone === "work-active") statusOverrides[taskId] = "active";
                else if (endZone === "work-backlog") statusOverrides[taskId] = "backlog";
            }

            try {
                const res = await apiFetch("/tasks/api/tasks/reorder", {
                    method: "POST",
                    body: { ordered_ids: orderedIds, status_overrides: statusOverrides },
                });
                appState = res.state;
                renderAll();
                if (startZone !== endZone) {
                    showToast(endZone === "work-active" ? "Moved to This Week" : "Moved to Backlog");
                }
            } catch (err) {
                showToast(err.message);
                renderAll();
            }
        };

        document.addEventListener("pointerup", finishDrag);
        document.addEventListener("pointercancel", finishDrag);
    }

    function isCompatibleZone(startZone, targetZone) {
        if (startZone === targetZone) return true;
        return startZone.startsWith("work-") && targetZone.startsWith("work-");
    }

    function getDragAfterElement(container, y, draggingCard) {
        const siblings = Array.from(container.querySelectorAll(".task-card[data-task-id]"))
            .filter((el) => el !== draggingCard);
        let closest = { offset: Number.NEGATIVE_INFINITY, element: null };
        siblings.forEach((child) => {
            const box = child.getBoundingClientRect();
            const offset = y - box.top - box.height / 2;
            if (offset < 0 && offset > closest.offset) {
                closest = { offset, element: child };
            }
        });
        return closest.element;
    }

    function getListSignature() {
        return Array.from(document.querySelectorAll(".task-card[data-task-id]"))
            .map((c) => c.dataset.taskId)
            .join(",");
    }

    // Project Modal
    window.openProjectModal = function () {
        document.getElementById("pf-name").value = "";
        document.getElementById("project-modal").classList.remove("hidden");
        setTimeout(() => document.getElementById("pf-name").focus(), 40);
    };

    window.pickProjectColor = function (btn) {
        selectedProjectColor = btn.dataset.color;
        document.querySelectorAll("#pf-colors .swatch").forEach((s) => s.classList.remove("active"));
        btn.classList.add("active");
    };

    window.saveProjectForm = async function (ev) {
        ev.preventDefault();
        const name = document.getElementById("pf-name").value.trim();
        if (!name) return;
        try {
            const res = await apiFetch("/tasks/api/projects", {
                method: "POST",
                body: { name, color: selectedProjectColor },
            });
            appState = res.state;
            closeModal("project-modal");
            renderAll();
            showToast("Project created");
        } catch (e) {
            showToast(e.message);
        }
    };

    // Settings Modal
    window.openSettingsModal = function () {
        const s = (appState && appState.settings) || {};
        document.getElementById("sf-goal").value = s.daily_points_goal || 100;
        document.getElementById("sf-work-hours").value = s.work_week_hours || 25;
        document.getElementById("sf-sat-hours").value = s.weekend_sat_hours || 3;
        document.getElementById("sf-sun-hours").value = s.weekend_sun_hours || 2;
        document.getElementById("sf-sound").checked = s.sound_enabled !== false;
        document.getElementById("sf-weekday-chores").checked = !!s.show_weekday_house_chores;
        document.getElementById("settings-modal").classList.remove("hidden");
    };

    window.saveSettingsForm = async function (ev) {
        ev.preventDefault();
        const payload = {
            daily_points_goal: Number(document.getElementById("sf-goal").value || 100),
            work_week_hours: Number(document.getElementById("sf-work-hours").value || 25),
            weekend_sat_hours: Number(document.getElementById("sf-sat-hours").value || 3),
            weekend_sun_hours: Number(document.getElementById("sf-sun-hours").value || 2),
            sound_enabled: document.getElementById("sf-sound").checked,
            show_weekday_house_chores: document.getElementById("sf-weekday-chores").checked,
        };
        try {
            const res = await apiFetch("/tasks/api/settings", { method: "PUT", body: payload });
            appState = res.state;
            closeModal("settings-modal");
            renderAll();
            showToast("Settings saved");
        } catch (e) {
            showToast(e.message);
        }
    };

    window.seedSampleTasks = async function () {
        try {
            const res = await apiFetch("/tasks/api/seed-samples", { method: "POST" });
            appState = res.state;
            closeModal("settings-modal");
            renderAll();
            showToast(res.added > 0 ? `Loaded ${res.added} starter tasks` : "Sample tasks already present");
        } catch (e) {
            showToast(e.message);
        }
    };

    // Init & Query Param Deep-Linking
    document.addEventListener("DOMContentLoaded", async () => {
        const params = new URLSearchParams(window.location.search);
        const tabParam = params.get("tab");
        if (tabParam && ["today", "habits", "house", "work", "stats"].includes(tabParam)) {
            activeTab = tabParam;
            document.querySelectorAll(".module-tab").forEach((btn) => {
                btn.classList.toggle("active", btn.dataset.tab === activeTab);
            });
        }

        initDragAndDrop();
        await loadState();

        if (activeTab === "stats") {
            loadStatsAndRender();
        }
        const plannerParam = params.get("planner");
        if (plannerParam === "weekend") openWeekendPlanner();
        else if (plannerParam === "week") openWeekPlanner();
        else if (plannerParam === "review") openWeekReview();
    });
})();
