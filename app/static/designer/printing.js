// What the label designer and the print link page share: the printer they
// print on and what the server tells of a job. Needs no configuration.

export const printersIn = data => Array.isArray(data.printers) ? data.printers : [data];

// The printer wanted by its path, e.g. picked in this browser, as listed: of
// several on that path, e.g. demo printers, the one of the name remembered.
// gone is the one remembered where the list lacks it.
export function keptPrinter(printers, want, remembered) {
    const name = remembered.find(o => o && o.path === want);
    const kept = want && (printers.find(p => p.path === want && (!name || p.name === name.name)) || printers.find(p => p.path === want));
    return { kept: kept || null, gone: !kept && name ? name : null };
}
// Without one wanted: the one the server selects, else the first
export const firstPrinter = (printers, selected) => printers.find(p => p.path === selected) || printers[0] || null;

// A job's answer from /api/queue/<job> with its HTTP status, for entry
// ({ start, seen, seenAt }): [state, message] once it ended, else null. A
// job read longer ago may have printed since, e.g. while the tab was hidden.
const SEEN_FRESH = 5000;
export function jobEnd(status, data, entry, now = Date.now()) {
    if (status === 404) {
        const stale = !(now - (entry.seenAt || 0) < SEEN_FRESH);
        if (!data.start || data.start === entry.start) return ['unknown', 'Its outcome is no longer known'];
        if (entry.seen === 'printing' || stale) return ['unknown', 'The label designer was restarted while it printed'];
        return ['failed', 'The label designer was restarted before it printed'];
    }
    if (data.state === 'printed') return ['printed', ''];
    if (data.state === 'failed' || data.state === 'removed') return ['failed', data.message || 'It was not printed'];
    if (data.state === 'unknown') return ['unknown', data.message];
    if (!data.state && entry.seen === 'failed') return ['failed', 'It was not printed'];
    return null;
}

// A line ({ waiting, held }) stopped by a job that did not print
export const heldText = line => `Not printed: ${line.held.replace(/\.$/, '')}. ${line.waiting.length} waiting.`;
