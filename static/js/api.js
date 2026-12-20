/**
 * API Layer for Garmin Dashboard
 * All API calls and data fetching logic
 */

// ============================================================================
// MAIN DATA FETCHING
// ============================================================================

// Cache for preloaded long-term data
window.preloadedData = {};
window.cachedActivityInsights = {};

/**
 * Visually indicate active background Garmin sync on affected cards.
 */
window.setCardsSyncingState = function (isSyncing) {
    const cards = document.querySelectorAll('.glance-card, #readiness-hero-section');
    cards.forEach(card => {
        card.classList.toggle('metric-card-syncing', Boolean(isSyncing));
        const header = card.querySelector('.glance-card-header, .readiness-title') || card;
        let pill = card.querySelector('.metric-sync-pill');
        if (isSyncing) {
            if (!pill) {
                pill = document.createElement('div');
                pill.className = 'metric-sync-pill';
                pill.innerHTML = '<span class="sync-dot"></span><span>Updating from Garmin…</span>';
                header.appendChild(pill);
            } else if (pill.parentElement !== header) {
                header.appendChild(pill);
            }
        } else if (pill) {
            pill.remove();
        }
    });
};

/**
 * Replace stale AI blurbs with a subtle "Refreshing insight…" placeholder until
 * regeneration completes against the current metric snapshot.
 */
window.showRefreshingInsightsPlaceholder = function () {
    const headlineEl = document.getElementById('ai-headline');
    if (headlineEl && !headlineEl.dataset.isGenerating) {
        headlineEl.textContent = 'Refreshing insight…';
    }
    const keys = ['steps', 'sleep', 'hydration', 'hr', 'stress', 'hrv', 'im', 'weight'];
    keys.forEach(key => {
        const blurbEl = document.getElementById(`ai-blurb-${key}`);
        const pillEl = document.getElementById(`ai-pill-${key}`);
        if (blurbEl && pillEl) {
            blurbEl.textContent = 'Refreshing insight…';
            pillEl.classList.add('is-refreshing');
            pillEl.style.display = 'flex';
        }
    });
};

/**
 * Update the last-sync header pill with actual sync status
 */
window.updateLastSyncDisplay = function (lastSync, isSyncing, isOffline) {
    const el = document.getElementById('last-sync');
    if (window.setCardsSyncingState) {
        window.setCardsSyncingState(Boolean(isSyncing && !isOffline));
    }
    if (!el) return;

    el.style.cursor = 'pointer';

    if (lastSync && (lastSync.display || lastSync.timestamp)) {
        window._lastKnownSyncInfo = lastSync;
    } else if (!lastSync && window._lastKnownSyncInfo) {
        lastSync = window._lastKnownSyncInfo;
    }

    if (isOffline) {
        el.textContent = 'Offline Mode';
        el.title = 'Dashboard is running in offline mode with cached data';
        return;
    }

    let timeText = '';
    if (lastSync) {
        if (lastSync.display) {
            timeText = lastSync.display;
        } else if (lastSync.timestamp) {
            const d = new Date(lastSync.timestamp * 1000);
            const isToday = d.toDateString() === new Date().toDateString();
            timeText = isToday
                ? d.toLocaleTimeString()
                : `${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}, ${d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`;
        }
    }

    if (isSyncing) {
        el.innerHTML = `<span class="sync-spinner" style="display:inline-block; animation: spin 1.5s linear infinite; margin-right: 5px;">🔄</span> ${timeText ? 'Last synced: ' + timeText + ' (updating...)' : 'Syncing with Garmin...'}`;
        el.title = 'Updating latest Garmin data in background...';
    } else if (timeText) {
        el.textContent = `Last synced: ${timeText}`;
        el.title = 'Click to sync now with Garmin Connect';
    } else {
        el.textContent = 'Last synced: Just now';
        el.title = 'Click to sync now with Garmin Connect';
    }
};

/**
 * Poll background sync status and update UI seamlessly on completion
 */
window.pollSyncStatus = function () {
    if (window._syncPollTimer) return; // Already polling

    let pollCount = 0;
    const maxPolls = 40; // 40 * 2.5s = 100s max

    window._syncPollTimer = setInterval(async () => {
        pollCount++;
        try {
            const res = await fetch('/api/sync_status');
            if (res.ok) {
                const status = await res.json();
                if (!status.syncing) {
                    // Sync complete!
                    clearInterval(window._syncPollTimer);
                    window._syncPollTimer = null;

                    if (window.updateLastSyncDisplay) {
                        window.updateLastSyncDisplay(status.last_sync, false, false);
                    }

                    // Refresh dashboard silently with updated Garmin data
                    if (window.refreshDashboardDataSilently) {
                        window.refreshDashboardDataSilently();
                    }
                    return;
                }
            }
        } catch (e) {
            console.warn('Sync status poll error:', e);
        }

        if (pollCount >= maxPolls) {
            clearInterval(window._syncPollTimer);
            window._syncPollTimer = null;
            if (window.updateLastSyncDisplay) {
                window.updateLastSyncDisplay(window._lastKnownSyncInfo || null, false, false);
            }
        }
    }, 2500);
};

const DASH_CACHE_KEY = 'garmin_dash_bootstrap_v1';

function _saveDashboardSnapshot(boot) {
    if (!boot || !boot.stats) return;
    try {
        localStorage.setItem(DASH_CACHE_KEY, JSON.stringify({
            stats: boot.stats,
            today_1d: boot.today_1d || {},
            history: boot.history || {},
            goals_config: boot.goals_config || null,
            ytd: boot.ytd || null,
            last_sync: boot.last_sync || null,
            saved_at: Date.now()
        }));
    } catch (e) {
        try {
            localStorage.setItem(DASH_CACHE_KEY, JSON.stringify({
                stats: boot.stats,
                goals_config: boot.goals_config || null,
                last_sync: boot.last_sync || null,
                saved_at: Date.now()
            }));
        } catch (err) {
            // ignore quota errors
        }
    }
}

window.hydrateDashboardFromCache = function () {
    try {
        const raw = localStorage.getItem(DASH_CACHE_KEY);
        if (!raw) return false;
        const cached = JSON.parse(raw);
        if (!cached || !cached.stats) return false;

        if (window.updateDashboard) {
            window.updateDashboard(cached.stats, cached.today_1d || {}, cached.history || {}, cached.meta || {});
        }
        if (cached.goals_config && window.updateGoalsConfig) {
            window.updateGoalsConfig(cached.goals_config);
        }
        if (cached.ytd && window.renderYTDChart) {
            window.renderYTDChart('ytdCyclingChart', cached.ytd.labels, cached.ytd.cycling);
            window.renderYTDChart('ytdRunningChart', cached.ytd.labels, cached.ytd.running);
        }
        if (window.updateLastSyncDisplay) {
            window.updateLastSyncDisplay(cached.last_sync, true, false);
        }
        return true;
    } catch (e) {
        return false;
    }
};

/**
 * Silently refresh dashboard metrics and visuals after background sync completes
 */
window.refreshDashboardDataSilently = async function () {
    try {
        const bootRes = await fetch('/api/dashboard_bootstrap');
        if (!bootRes.ok) return;
        const boot = await bootRes.json();
        if (boot.error) return;
        _saveDashboardSnapshot(boot);
        const bootMeta = {
            local_today: boot.local_today,
            metric_dates: boot.metric_dates || {},
            metric_synced_at: boot.metric_synced_at || {},
            metrics_signature: boot.metrics_signature || null,
            metrics_hash: boot.metrics_hash || null,
            source_synced_at: boot.source_synced_at || null
        };
        window._latestMetricsSignature = bootMeta.metrics_signature;
        window._latestMetricsHash = bootMeta.metrics_hash;

        // 1. Single-pass swap: metrics, date badges, and matched AI insights together
        if (boot.stats && window.updateDashboard) {
            window.updateDashboard(boot.stats, boot.today_1d, boot.history, bootMeta);
        }

        // 2. Cache updated historical & 1d items
        const hist = boot.history || {};
        const today1d = boot.today_1d || {};
        const todayObj = new Date();

        if (window.populateChartCache) {
            if (hist.steps) window.populateChartCache('steps', '1w', todayObj, hist.steps);
            if (hist.hr) window.populateChartCache('hr', '1w', todayObj, hist.hr);
            if (hist.stress) window.populateChartCache('stress', '1w', todayObj, hist.stress);
            if (hist.sleep) window.populateChartCache('sleep', '1w', todayObj, hist.sleep);
            if (hist.weight) window.populateChartCache('weight', '1m', todayObj, hist.weight);
            if (hist.hydration) window.populateChartCache('hydration', '1w', todayObj, hist.hydration);
            if (hist.hrv) window.populateChartCache('hrv', '1w', todayObj, hist.hrv);
            if (hist.intensity_minutes) window.populateChartCache('intensity_minutes', '1w', todayObj, hist.intensity_minutes);

            if (today1d.sleep) window.populateChartCache('sleep', '1d', todayObj, today1d.sleep);
            if (today1d.hydration) window.populateChartCache('hydration', '1d', todayObj, today1d.hydration);
            if (today1d.hrv) window.populateChartCache('hrv', '1d', todayObj, today1d.hrv);
            if (today1d.hr) window.populateChartCache('hr', '1d', todayObj, today1d.hr);
            if (today1d.stress) window.populateChartCache('stress', '1d', todayObj, today1d.stress);
            if (today1d.intensity_minutes) window.populateChartCache('intensity_minutes', '1d', todayObj, today1d.intensity_minutes);
        }

        // 3. Re-render active visuals ONLY if the modal pane is currently open/visible
        const metricModal = document.getElementById('metricDetailModal');
        const isModalActive = metricModal && metricModal.classList.contains('active');
        const isPaneActive = (id) => isModalActive && document.getElementById(id) && document.getElementById(id).style.display !== 'none';

        if (isPaneActive('modal-pane-hr') && (!window.currentHRRange || window.currentHRRange === '1d' || window.currentHRRange === '1w') && window.isDateToday(window.currentHREndDate) && window.renderHRVisual) {
            const hrData = (window.currentHRRange === '1d' ? today1d.hr : hist.hr);
            if (hrData) window.renderHRVisual(hrData);
        }
        if (isPaneActive('modal-pane-stress') && (!window.currentStressRange || window.currentStressRange === '1d' || window.currentStressRange === '1w') && window.isDateToday(window.currentStressEndDate) && window.renderStressVisual) {
            const stressData = (window.currentStressRange === '1d' ? today1d.stress : hist.stress);
            if (stressData) window.renderStressVisual(stressData);
        }
        if (isPaneActive('modal-pane-sleep') && (!window.currentSleepRange || window.currentSleepRange === '1d' || window.currentSleepRange === '1w') && window.isDateToday(window.currentSleepEndDate) && window.renderSleepVisual) {
            const sleepData = (window.currentSleepRange === '1d' ? today1d.sleep : hist.sleep);
            if (sleepData) window.renderSleepVisual(sleepData);
        }
        if (isPaneActive('modal-pane-hydration') && (!window.currentHydrationRange || window.currentHydrationRange === '1d' || window.currentHydrationRange === '1w') && window.isDateToday(window.currentHydrationEndDate) && window.renderHydrationVisual) {
            const hydData = (window.currentHydrationRange === '1d' ? today1d.hydration : hist.hydration);
            if (hydData) window.renderHydrationVisual(hydData);
        }
        if (isPaneActive('modal-pane-hrv') && (!window.currentHRVRange || window.currentHRVRange === '1d' || window.currentHRVRange === '1w') && window.isDateToday(window.currentHRVEndDate) && window.renderHRVVisual) {
            const hrvData = (window.currentHRVRange === '1d' ? today1d.hrv : hist.hrv);
            if (hrvData) window.renderHRVVisual(hrvData);
        }
        if (isPaneActive('modal-pane-im') && (!window.currentIMRange || window.currentIMRange === '1d' || window.currentIMRange === '1w') && window.isDateToday(window.currentIMEndDate) && window.renderIntensityMinutesVisualV2) {
            const imData = (window.currentIMRange === '1d' ? today1d.intensity_minutes : hist.intensity_minutes);
            if (imData) window.renderIntensityMinutesVisualV2(imData);
        }
        if (isPaneActive('modal-pane-steps') && (!window.currentStepsRange || window.currentStepsRange === '1w') && window.isDateToday(window.currentStepsEndDate) && hist.steps && window.renderStepsVisual) {
            window.renderStepsVisual(hist.steps);
        }
        if (isPaneActive('modal-pane-weight') && (!window.currentWeightRange || window.currentWeightRange === '1m') && window.isDateToday(window.currentWeightEndDate) && hist.weight && window.renderWeightChart) {
            window.renderWeightChart(hist.weight, '1m');
        }

        // 4. Update AI Insights if present and matched; otherwise show subtle placeholder & regenerate
        if (boot.ai_insights && !boot.ai_insights_stale && window.renderAIInsights) {
            window.renderAIInsights(boot.ai_insights, bootMeta.metrics_signature, bootMeta.metrics_hash);
        } else {
            if (window.showRefreshingInsightsPlaceholder) {
                window.showRefreshingInsightsPlaceholder();
            }
            if (window.fetchAIInsights) {
                window.fetchAIInsights(false);
            }
        }

        // 5. Brief gentle highlight on the sync pill
        const pill = document.getElementById('last-sync');
        if (pill) {
            pill.style.transition = 'all 0.3s ease';
            pill.style.borderColor = 'rgba(74, 222, 128, 0.7)';
            pill.style.boxShadow = '0 0 12px rgba(74, 222, 128, 0.25)';
            setTimeout(() => {
                pill.style.borderColor = 'rgba(255, 255, 255, 0.1)';
                pill.style.boxShadow = 'none';
            }, 1800);
        }
    } catch (err) {
        console.warn('Silent refresh error:', err);
    }
};

/**
 * Manually trigger background sync on click
 */
window.manualTriggerSync = async function () {
    const el = document.getElementById('last-sync');
    if (el) {
        el.innerHTML = `<span class="sync-spinner" style="display:inline-block; animation: spin 1.5s linear infinite; margin-right: 5px;">🔄</span> Syncing with Garmin...`;
    }
    try {
        const res = await fetch('/api/trigger_sync', { method: 'POST' });
        if (res.ok) {
            const payload = await res.json().catch(() => ({}));
            if (payload.started || payload.syncing) {
                if (window.setCardsSyncingState) window.setCardsSyncingState(true);
                window.pollSyncStatus();
            } else {
                if (window.setCardsSyncingState) window.setCardsSyncingState(false);
                if (el && payload.message) {
                    el.textContent = payload.message;
                    el.title = 'Click to retry after cooldown';
                    setTimeout(() => {
                        if (window.updateLastSyncDisplay) {
                            window.updateLastSyncDisplay(payload.last_sync || window._lastKnownSyncInfo, false, false);
                        }
                    }, 3500);
                } else if (window.updateLastSyncDisplay) {
                    window.updateLastSyncDisplay(payload.last_sync || window._lastKnownSyncInfo, false, false);
                }
            }
        }
    } catch (err) {
        console.error('Trigger sync error:', err);
        if (window.setCardsSyncingState) window.setCardsSyncingState(false);
    }
};

window.fetchDashboardData = async function () {
    // Hydrate immediately from last cached snapshot to eliminate "-- / Syncing..." flash
    if (window.hydrateDashboardFromCache) {
        window.hydrateDashboardFromCache();
    }
    try {
        let isOffline = false;
        let bootstrapSuccess = false;

        // 1. Instant Consolidated Bootstrap Request
        try {
            const bootRes = await fetch('/api/dashboard_bootstrap');
            if (bootRes.ok) {
                const boot = await bootRes.json();
                if (!boot.error) {
                    bootstrapSuccess = true;
                    isOffline = (boot.stats || {}).offline_mode;
                    _saveDashboardSnapshot(boot);
                    const bootMeta = {
                        local_today: boot.local_today,
                        metric_dates: boot.metric_dates || {},
                        metric_synced_at: boot.metric_synced_at || {},
                        metrics_signature: boot.metrics_signature || null,
                        metrics_hash: boot.metrics_hash || null,
                        source_synced_at: boot.source_synced_at || null
                    };
                    window._latestMetricsSignature = bootMeta.metrics_signature;
                    window._latestMetricsHash = bootMeta.metrics_hash;

                    // Hydrate dashboard cards & stats (with per-metric date badges)
                    if (boot.stats && window.updateDashboard) {
                        window.updateDashboard(boot.stats, boot.today_1d, boot.history, bootMeta);
                    }

                    // Hydrate goals config & donut meters
                    if (boot.goals_config && window.updateGoalsConfig) {
                        window.updateGoalsConfig(boot.goals_config);
                    }

                    // Hydrate YTD charts
                    if (boot.ytd && window.renderYTDChart) {
                        window.renderYTDChart('ytdCyclingChart', boot.ytd.labels, boot.ytd.cycling);
                        window.renderYTDChart('ytdRunningChart', boot.ytd.labels, boot.ytd.running);
                    }

                    // Cache 1w / 1m historical data from bootstrap payload
                    const hist = boot.history || {};
                    const today1d = boot.today_1d || {};
                    const todayObj = new Date();

                    if (window.populateChartCache) {
                        if (hist.steps) window.populateChartCache('steps', '1w', todayObj, hist.steps);
                        if (hist.hr) window.populateChartCache('hr', '1w', todayObj, hist.hr);
                        if (hist.stress) window.populateChartCache('stress', '1w', todayObj, hist.stress);
                        if (hist.sleep) window.populateChartCache('sleep', '1w', todayObj, hist.sleep);
                        if (hist.weight) window.populateChartCache('weight', '1m', todayObj, hist.weight);
                        if (hist.hydration) window.populateChartCache('hydration', '1w', todayObj, hist.hydration);
                        if (hist.hrv) window.populateChartCache('hrv', '1w', todayObj, hist.hrv);
                        if (hist.intensity_minutes) window.populateChartCache('intensity_minutes', '1w', todayObj, hist.intensity_minutes);

                        // Cache 1d items
                        if (today1d.sleep) window.populateChartCache('sleep', '1d', todayObj, today1d.sleep);
                        if (today1d.hydration) window.populateChartCache('hydration', '1d', todayObj, today1d.hydration);
                        if (today1d.hrv) window.populateChartCache('hrv', '1d', todayObj, today1d.hrv);
                        if (today1d.hr) window.populateChartCache('hr', '1d', todayObj, today1d.hr);
                        if (today1d.stress) window.populateChartCache('stress', '1d', todayObj, today1d.stress);
                        if (today1d.intensity_minutes) window.populateChartCache('intensity_minutes', '1d', todayObj, today1d.intensity_minutes);
                    }

                    // Render drilldown visuals ONLY if the modal pane is currently open
                    const initMetricModal = document.getElementById('metricDetailModal');
                    const isInitModalActive = initMetricModal && initMetricModal.classList.contains('active');
                    const isInitPaneActive = (id) => isInitModalActive && document.getElementById(id) && document.getElementById(id).style.display !== 'none';

                    if (isInitPaneActive('modal-pane-hr') && (!window.currentHRRange || window.currentHRRange === '1d' || window.currentHRRange === '1w') && window.isDateToday(window.currentHREndDate) && window.renderHRVisual) {
                        const hrData = (window.currentHRRange === '1d' ? today1d.hr : hist.hr);
                        if (hrData) window.renderHRVisual(hrData);
                    }
                    if (isInitPaneActive('modal-pane-stress') && (!window.currentStressRange || window.currentStressRange === '1d' || window.currentStressRange === '1w') && window.isDateToday(window.currentStressEndDate) && window.renderStressVisual) {
                        const stressData = (window.currentStressRange === '1d' ? today1d.stress : hist.stress);
                        if (stressData) window.renderStressVisual(stressData);
                    }
                    if (isInitPaneActive('modal-pane-sleep') && (!window.currentSleepRange || window.currentSleepRange === '1d' || window.currentSleepRange === '1w') && window.isDateToday(window.currentSleepEndDate) && window.renderSleepVisual) {
                        const sleepData = (window.currentSleepRange === '1d' ? today1d.sleep : hist.sleep);
                        if (sleepData) window.renderSleepVisual(sleepData);
                    }
                    if (isInitPaneActive('modal-pane-hydration') && (!window.currentHydrationRange || window.currentHydrationRange === '1d' || window.currentHydrationRange === '1w') && window.isDateToday(window.currentHydrationEndDate) && window.renderHydrationVisual) {
                        const hydData = (window.currentHydrationRange === '1d' ? today1d.hydration : hist.hydration);
                        if (hydData) window.renderHydrationVisual(hydData);
                    }
                    if (isInitPaneActive('modal-pane-hrv') && (!window.currentHRVRange || window.currentHRVRange === '1d' || window.currentHRVRange === '1w') && window.isDateToday(window.currentHRVEndDate) && window.renderHRVVisual) {
                        const hrvData = (window.currentHRVRange === '1d' ? today1d.hrv : hist.hrv);
                        if (hrvData) window.renderHRVVisual(hrvData);
                    }
                    if (isInitPaneActive('modal-pane-im') && (!window.currentIMRange || window.currentIMRange === '1d' || window.currentIMRange === '1w') && window.isDateToday(window.currentIMEndDate) && window.renderIntensityMinutesVisualV2) {
                        const imData = (window.currentIMRange === '1d' ? today1d.intensity_minutes : hist.intensity_minutes);
                        if (imData) window.renderIntensityMinutesVisualV2(imData);
                    }
                    if (isInitPaneActive('modal-pane-steps') && (!window.currentStepsRange || window.currentStepsRange === '1w') && window.isDateToday(window.currentStepsEndDate) && hist.steps && window.renderStepsVisual) {
                        window.renderStepsVisual(hist.steps);
                    }
                    if (isInitPaneActive('modal-pane-weight') && (!window.currentWeightRange || window.currentWeightRange === '1m') && window.isDateToday(window.currentWeightEndDate) && hist.weight && window.renderWeightChart) {
                        window.renderWeightChart(hist.weight, '1m');
                    }

                    if (boot.ai_insights && !boot.ai_insights_stale && window.renderAIInsights) {
                        window._needsAiRefresh = false;
                        window.renderAIInsights(boot.ai_insights, bootMeta.metrics_signature, bootMeta.metrics_hash);
                    } else {
                        window._needsAiRefresh = true;
                        if (window.showRefreshingInsightsPlaceholder) {
                            window.showRefreshingInsightsPlaceholder();
                        }
                    }

                    if (window.updateLastSyncDisplay) {
                        window.updateLastSyncDisplay(boot.last_sync, boot.sync_in_progress, isOffline);
                    }
                    if (boot.sync_in_progress && !isOffline && window.pollSyncStatus) {
                        window.pollSyncStatus();
                    }

                    if (isOffline && window.showError) {
                        window.showError("⚠️ Cannot connect to Garmin Connect. Dashboard is running in Offline Cached Mode.");
                    }
                }
            }
        } catch (bootErr) {
            console.warn('Bootstrap fetch failed, falling back to modular endpoints:', bootErr);
        }

        // 2. Secondary asynchronous loaders (Calendar, Nutrition, Calorie History)
        if (bootstrapSuccess) {
            // Bootstrap already loaded & cached stats, today_1d, history, goals, and YTD.
            // Fire secondary sub-panels in background without blocking dashboard readiness.
            Promise.allSettled([
                window.fetchCalendarData ? window.fetchCalendarData() : Promise.resolve(),
                window.fetchNutritionData ? window.fetchNutritionData() : Promise.resolve(),
                window.fetchCalorieHistory ? window.fetchCalorieHistory() : Promise.resolve()
            ]).catch(err => console.warn('Secondary data fetch issue:', err));
        } else {
            // Fallback to legacy individual fetches if bootstrap did not succeed
            const fallbackPromises = [
                window.fetchCalendarData ? window.fetchCalendarData() : Promise.resolve(),
                window.fetchNutritionData ? window.fetchNutritionData() : Promise.resolve(),
                window.fetchCalorieHistory ? window.fetchCalorieHistory() : Promise.resolve(),
                window.fetchWeightHistory ? window.fetchWeightHistory() : Promise.resolve(),
                window.fetchStepsHistory ? window.fetchStepsHistory() : Promise.resolve(),
                window.fetchHRHistory ? window.fetchHRHistory() : Promise.resolve(),
                window.fetchStressHistory ? window.fetchStressHistory() : Promise.resolve(),
                window.fetchSleepHistory ? window.fetchSleepHistory() : Promise.resolve(),
                window.fetchHydrationHistory ? window.fetchHydrationHistory() : Promise.resolve(),
                window.fetchHRVHistory ? window.fetchHRVHistory() : Promise.resolve(),
                window.fetchIMHistory ? window.fetchIMHistory() : Promise.resolve()
            ];

            // Fetch basic stats
            const statsRes = await fetch('/api/stats');
            if (statsRes.ok) {
                const stats = await statsRes.json();
                if (!stats.error) {
                    isOffline = stats.offline_mode;
                    if (window.updateDashboard) window.updateDashboard(stats);
                }
            }

            const [goalsRes, ltRes, ytdRes] = await Promise.allSettled([
                fetch('/api/goals_config'),
                fetch('/api/longterm_stats'),
                fetch('/api/ytd_mileage_comparison')
            ]);

            if (goalsRes.status === 'fulfilled' && goalsRes.value.ok) {
                const goalsConfig = await goalsRes.value.json();
                if (!goalsConfig.error) {
                    if (ltRes.status === 'fulfilled' && ltRes.value.ok) {
                        const ltStats = await ltRes.value.json();
                        if (!ltStats.error) {
                            goalsConfig.monthly.running_actual = (ltStats.month || {}).running || 0;
                            goalsConfig.monthly.cycling_actual = (ltStats.month || {}).cycling || 0;
                            goalsConfig.yearly.running_actual = (ltStats.year || {}).running || 0;
                            goalsConfig.yearly.cycling_actual = (ltStats.year || {}).cycling || 0;
                        }
                    }
                    if (window.updateGoalsConfig) window.updateGoalsConfig(goalsConfig);
                }
            }

            if (ytdRes.status === 'fulfilled' && ytdRes.value.ok) {
                const ytdData = await ytdRes.value.json();
                if (!ytdData.error && window.renderYTDChart) {
                    window.renderYTDChart('ytdCyclingChart', ytdData.labels, ytdData.cycling);
                    window.renderYTDChart('ytdRunningChart', ytdData.labels, ytdData.running);
                }
            }

            await Promise.allSettled(fallbackPromises);
        }

        // Background / Low-priority tasks
        if (window.fetchAIInsights && (!bootstrapSuccess || window._needsAiRefresh)) {
            window.fetchAIInsights(false);
        }
        if (window.fetchProactiveSuggestions) window.fetchProactiveSuggestions();

        if (!bootstrapSuccess && window.updateLastSyncDisplay) {
            window.updateLastSyncDisplay(window._lastKnownSyncInfo || null, false, isOffline);
        }

        setTimeout(() => {
            window.fetchActivityHeatmap();
            if (window.updateGlobalHeatmap) window.updateGlobalHeatmap();
        }, 1200);

    } catch (error) {
        console.error('Error fetching dashboard data:', error);
        if (window.updateLastSyncDisplay) {
            window.updateLastSyncDisplay(window._lastKnownSyncInfo || null, false, false);
        }
        if (window.showError) window.showError('Failed to load dashboard data');
    }
};

/**
 * Format a cache age into a human-readable string
 */
function formatCacheAge(seconds) {
    if (seconds < 60) return 'just now';
    if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
    const hours = Math.floor(seconds / 3600);
    const mins = Math.round((seconds % 3600) / 60);
    return mins > 0 ? `${hours}h ${mins}m ago` : `${hours}h ago`;
}

/**
 * Update the cache age badge in the AI header
 */
function updateCacheAgeBadge(data) {
    let badge = document.getElementById('ai-cache-age');
    if (!badge) {
        const header = document.querySelector('.ai-header');
        if (header) {
            badge = document.createElement('div');
            badge.id = 'ai-cache-age';
            badge.style.cssText = 'font-size: 0.7rem; color: var(--text-secondary); opacity: 0.7; margin-left: 0.5rem;';
            header.appendChild(badge);
        }
    }
    if (badge && data.cache_age_seconds !== undefined) {
        badge.textContent = `Updated ${formatCacheAge(data.cache_age_seconds)}`;
        badge.title = data.cached_at ? `Cached at: ${new Date(data.cached_at * 1000).toLocaleString()}` : '';
    }
}

/**
 * Ensure the refresh button exists in the AI header
 */
function ensureRefreshButton() {
    if (document.getElementById('ai-refresh-btn')) return;
    const header = document.querySelector('.ai-header');
    if (!header) return;

    const btn = document.createElement('button');
    btn.id = 'ai-refresh-btn';
    btn.innerHTML = '🔄 Refresh';
    btn.title = 'Force refresh AI insights (fetches new analysis from AI)';
    btn.style.cssText = `
        background: rgba(56, 189, 248, 0.1);
        border: 1px solid rgba(56, 189, 248, 0.3);
        color: #38bdf8;
        padding: 0.3rem 0.7rem;
        border-radius: 0.5rem;
        cursor: pointer;
        font-size: 0.75rem;
        font-weight: 600;
        transition: all 0.2s;
        margin-left: auto;
    `;
    btn.onmouseover = () => { btn.style.background = 'rgba(56, 189, 248, 0.25)'; };
    btn.onmouseout = () => { btn.style.background = 'rgba(56, 189, 248, 0.1)'; };
    btn.onclick = () => {
        if (window.fetchAIInsights) window.fetchAIInsights(true);
    };
    header.appendChild(btn);
}

/**
 * Render structured AI Insights into Hero banner, metric pills, and briefing modal
 */
window.renderAIInsights = function (data, expectedSig, expectedHash) {
    if (!data) return;

    // AI-blurb freshness gating: never render blurbs generated against a different metric snapshot
    const targetSig = expectedSig || window._latestMetricsSignature || null;
    const targetHash = expectedHash || window._latestMetricsHash || null;
    const sigMismatch = Boolean(targetSig && data.metrics_signature && data.metrics_signature !== targetSig);
    const hashMismatch = Boolean(targetHash && data.metrics_hash && data.metrics_hash !== targetHash);
    if (sigMismatch || hashMismatch) {
        if (window.showRefreshingInsightsPlaceholder) {
            window.showRefreshingInsightsPlaceholder();
        }
        return;
    }

    // 1. Daily Readiness Hero Banner
    const scoreEl = document.getElementById('ai-readiness-score');
    const gaugeCircle = document.getElementById('readiness-gauge-circle');
    const catEl = document.getElementById('ai-readiness-category');
    const headlineEl = document.getElementById('ai-headline');
    const workoutEl = document.getElementById('ai-recommended-workout');
    const prescriptionBox = document.getElementById('ai-prescription-box');
    const modelLabel = document.getElementById('ai-model-name');
    const modalModelBadge = document.getElementById('modal-ai-model-badge');

    const score = Math.round(data.readiness_score || 85);
    if (scoreEl) scoreEl.textContent = score;
    if (gaugeCircle) {
        gaugeCircle.setAttribute('stroke-dasharray', `${score}, 100`);
        if (score >= 80) {
            gaugeCircle.style.stroke = '#38bdf8';
        } else if (score >= 60) {
            gaugeCircle.style.stroke = '#4ade80';
        } else {
            gaugeCircle.style.stroke = '#fbbf24';
        }
    }

    if (catEl) {
        catEl.textContent = data.readiness_category || (score >= 80 ? 'Optimal' : (score >= 60 ? 'Good' : 'Moderate'));
        if (score >= 80) {
            catEl.style.color = '#38bdf8';
            catEl.style.borderColor = 'rgba(56, 189, 248, 0.4)';
            catEl.style.background = 'rgba(56, 189, 248, 0.15)';
        } else if (score >= 60) {
            catEl.style.color = '#4ade80';
            catEl.style.borderColor = 'rgba(74, 222, 128, 0.4)';
            catEl.style.background = 'rgba(74, 222, 128, 0.15)';
        } else {
            catEl.style.color = '#fbbf24';
            catEl.style.borderColor = 'rgba(251, 191, 36, 0.4)';
            catEl.style.background = 'rgba(251, 191, 36, 0.15)';
        }
    }

    if (headlineEl && data.headline) {
        headlineEl.textContent = data.headline;
    }

    if (workoutEl && data.recommended_workout) {
        workoutEl.textContent = data.recommended_workout;
        if (prescriptionBox) prescriptionBox.style.display = 'inline-flex';
    }

    const formattedModel = data.model_name && window.formatModelName ? window.formatModelName(data.model_name) : (data.model_name || '');
    if (modelLabel) modelLabel.textContent = formattedModel;
    if (modalModelBadge) modalModelBadge.textContent = formattedModel;

    // 2. Micro-Insights into Health Cards (Glance Blurbs)
    const glance = data.glance_insights || {};
    const mapping = {
        'steps': glance.steps,
        'sleep': glance.sleep,
        'hydration': glance.hydration,
        'hr': glance.heart_rate || glance.hr,
        'stress': glance.stress,
        'hrv': glance.hrv,
        'im': glance.intensity || glance.im || glance.intensity_minutes,
        'weight': glance.weight
    };

    for (const [key, text] of Object.entries(mapping)) {
        const blurbEl = document.getElementById(`ai-blurb-${key}`);
        const pillEl = document.getElementById(`ai-pill-${key}`);
        if (blurbEl && text) {
            blurbEl.textContent = text;
            if (pillEl) {
                pillEl.classList.remove('is-refreshing');
                pillEl.style.display = 'flex';
            }
        }
    }

    // 3. Full Briefing Modal Content
    if (window.safeSetHTML) {
        window.safeSetHTML('ai-daily-summary', data.daily_summary || 'No summary available.');
        window.safeSetHTML('ai-yesterday-summary', data.yesterday_summary || 'No recap available.');
        window.safeSetHTML('ai-suggestions', data.suggestions || 'No suggestions available.');
    }

    // Top highlights chips in briefing modal
    const highlightsContainer = document.getElementById('ai-top-highlights');
    if (highlightsContainer) {
        const highlights = data.top_highlights || [];
        if (highlights.length > 0) {
            highlightsContainer.innerHTML = highlights.map(h => `<span class="ai-highlight-chip">${h}</span>`).join('');
            highlightsContainer.style.display = 'flex';
        } else {
            highlightsContainer.style.display = 'none';
        }
    }

    // Cache activity insights
    if (data.activity_insights) {
        data.activity_insights.forEach(insight => {
            if (insight.activity_id) window.cachedActivityInsights[insight.activity_id] = insight;
        });
    }
};

/**
 * Fetch and render AI Insights
 * @param {boolean} forceRefresh - If true, bypass cache and regenerate from AI
 */
window.fetchAIInsights = async function (forceRefresh = false) {
    const reqSeq = (window._aiRequestSeq = (window._aiRequestSeq || 0) + 1);
    const headlineEl = document.getElementById('ai-headline');
    const refreshBtn = document.getElementById('ai-refresh-btn');

    if (refreshBtn) {
        refreshBtn.disabled = true;
        refreshBtn.style.opacity = '0.5';
    }

    if (forceRefresh && headlineEl) {
        headlineEl.textContent = "Connecting to AI analyst & synthesizing fresh biometrics...";
    }

    try {
        const url = forceRefresh ? '/api/ai_insights?force_refresh=true' : '/api/ai_insights';
        const res = await fetch(url);

        if (res.ok) {
            const data = await res.json();
            // Prevent stale/out-of-order responses from overwriting newer state
            if (reqSeq !== window._aiRequestSeq) return;
            if (data.cached_at && window._lastRenderedAiAt && data.cached_at < window._lastRenderedAiAt && !forceRefresh) {
                return;
            }

            if (data.error) {
                if (headlineEl) {
                    headlineEl.textContent = `Analysis notice: ${data.error}`;
                }
                return;
            }

            if (data.cached_at) window._lastRenderedAiAt = data.cached_at;
            // Render all components
            window.renderAIInsights(data);
        } else {
            throw new Error(`Server responded with ${res.status}`);
        }
    } catch (err) {
        console.error('AI insights error:', err);
        if (headlineEl) {
            headlineEl.textContent = "Athlete Intelligence is currently in offline mode.";
        }
    } finally {
        if (refreshBtn) {
            refreshBtn.disabled = false;
            refreshBtn.style.opacity = '1';
        }
    }
};

/**
 * Fetch calendar activities
 */
window.fetchCalendarData = async function () {
    let startStr, endStr;
    const date = window.calendarDate || new Date();
    const view = window.currentCalendarView || 'month';
    const year = date.getFullYear();
    const month = date.getMonth();

    if (view === 'year') {
        startStr = `${year}-01-01`; endStr = `${year}-12-31`;
    } else if (view === 'month') {
        const first = new Date(year, month, 1);
        const last = new Date(year, month + 1, 0);
        const startPad = (first.getDay() + 6) % 7;
        const endPad = 6 - ((last.getDay() + 6) % 7);
        startStr = window.getLocalDateStr(new Date(year, month, 1 - startPad));
        endStr = window.getLocalDateStr(new Date(year, month + 1, endPad));
    } else {
        const day = date.getDay();
        const diff = date.getDate() - day + (day == 0 ? -6 : 1);
        const start = new Date(date); start.setDate(diff);
        const end = new Date(start); end.setDate(start.getDate() + 6);
        startStr = window.getLocalDateStr(start); endStr = window.getLocalDateStr(end);
    }

    try {
        const res = await fetch(`/api/calendar_activities?start_date=${startStr}&end_date=${endStr}`);
        if (res.ok) {
            const activities = await res.json();
            if (window.renderDetailedCalendar) window.renderDetailedCalendar(activities, year, month);
        }
    } catch (e) { console.error("Calendar fetch error", e); }
}

/**
 * Fetch calorie history for trends chart
 */
window.fetchCalorieHistory = async function () {
    try {
        const endDate = window.currentCalorieEndDate || new Date();
        const range = window.currentCalorieRange || '1w';
        if (window.updateCalorieRange) {
            await window.updateCalorieRange(range, null);
        } else {
            const res = await fetch(`/api/calorie_history?range=${range}&end_date=${window.getLocalDateStr(endDate)}`);
            if (res.ok) {
                const data = await res.json();
                if (!data.error && window.renderCalorieChart) {
                    window.renderCalorieChart(data);
                    if (window.updateCalorieRangeLabel) window.updateCalorieRangeLabel();
                }
            }
        }
    } catch (err) {
        console.error('Calorie history error:', err);
    }
};

/**
 * Fetch nutrition data
 */
window.fetchNutritionData = async function () {
    const reqSeq = (window._nutritionReqSeq = (window._nutritionReqSeq || 0) + 1);
    try {
        const dateStr = window.getLocalDateStr(window.activeNutritionDate || new Date());
        const [logsRes, customRes, statsRes] = await Promise.all([
            fetch(`/api/nutrition/logs?date=${dateStr}`),
            fetch('/api/nutrition/custom_foods'),
            fetch(`/api/nutrition/analysis?date=${dateStr}&no_ai=true`).catch(() => null)
        ]);

        // Ignore stale out-of-order responses when user steps dates rapidly
        if (reqSeq !== window._nutritionReqSeq) return;

        let currentLogs = [];
        if (logsRes.ok) {
            currentLogs = await logsRes.json();
        }
        if (customRes.ok) {
            window.customFoods = await customRes.json();
        }

        let metabolic = { total: 0, active: 0, resting: 0 };
        let analysis = null;
        if (statsRes && statsRes.ok) {
            try {
                const analysisData = await statsRes.json();
                metabolic = analysisData.metabolic || metabolic;
                analysis = analysisData.analysis;
            } catch (mErr) {
                console.warn("Metabolic parse skipped/failed:", mErr);
            }
        }
        if (reqSeq !== window._nutritionReqSeq) return;
        if (window.updateNutritionUI) window.updateNutritionUI(currentLogs, metabolic, analysis);
    } catch (err) {
        console.error("Nutrition fetch error:", err);
    }
}

// ============================================================================
// ACTIVITY DATA
// ============================================================================

/**
 * Fetch activity heatmap data
 */
window.fetchActivityHeatmap = async function fetchActivityHeatmap() {
    try {
        const res = await fetch('/api/activity_heatmap');
        if (res.ok) {
            if (window.renderActivityHeatmap) window.renderActivityHeatmap(await res.json());
        }
    } catch (err) {
        console.error('Heatmap error:', err);
    }
}

/**
 * Fetch activity detail data
 * @param {number} id - Activity ID
 * @returns {Promise<Object>} Activity detail data
 */
async function fetchActivityDetail(id) {
    const res = await fetch(`/api/activity/${id}`);
    if (res.ok) {
        return await res.json();
    }
    throw new Error('Failed to fetch activity details');
}

// ============================================================================
// WEIGHT DATA
// ============================================================================

/**
 * Fetch weight history
 */
// Unified metric history delegates
window.fetchWeightHistory = async () => window.updateWeightRange && window.updateWeightRange();
window.fetchStepsHistory = async () => window.updateStepsRange && window.updateStepsRange();
window.fetchHRHistory = async () => window.updateHRRange && window.updateHRRange();
window.fetchStressHistory = async () => window.updateStressRange && window.updateStressRange();
window.fetchSleepHistory = async () => window.updateSleepRange && window.updateSleepRange();
window.fetchHydrationHistory = async () => window.updateHydrationRange && window.updateHydrationRange();
window.fetchHRVHistory = async () => window.updateHRVRange && window.updateHRVRange();
window.fetchIMHistory = async () => window.updateIMRange && window.updateIMRange();

async function preloadYearlyData() {
    const todayStr = window.getLocalDateStr(new Date());
    const endpoints = [
        { key: 'steps', url: `/api/steps_history?end_date=${todayStr}&range=1y` },
        { key: 'weight', url: `/api/weight_history?end_date=${todayStr}&range=1y` },
        { key: 'hr', url: `/api/hr_history?end_date=${todayStr}&range=1y` },
        { key: 'stress', url: `/api/stress_history?end_date=${todayStr}&range=1y` },
        { key: 'sleep', url: `/api/sleep_history?end_date=${todayStr}&range=1y` },
        { key: 'hydration', url: `/api/hydration_history?end_date=${todayStr}&range=1y` },
        { key: 'hrv', url: `/api/hrv?end_date=${todayStr}&range=1y` }
    ];

    // Stagger one-by-one so background preloading never competes with user actions
    for (const ep of endpoints) {
        try {
            await new Promise(r => setTimeout(r, 600));
            const res = await fetch(ep.url);
            if (res.ok) {
                const data = await res.json();
                if (data && !data.error) {
                    preloadedData[ep.key] = data;
                }
            }
        } catch (err) {
            // Silently ignore background preloading errors
        }
    }
}

