"use strict";

// Public cards sometimes repeat the facility around the room name, e.g.
// "Maple Ridge Leisure Centre - Fitness Studio (MU1) - Maple Ridge Leisure Centre".
// Group those rooms by facility for display only; retain the original location
// on every occurrence and recurring rule.
function locationLabel(location) {
    const full = String(location ?? "").trim().replace(/\s+/g, " ");
    if (!full) return "";
    const parts = full.split(/\s+-\s+/);
    const first = parts[0];
    if (parts.length > 1 && (
        first.toLowerCase() === parts[parts.length - 1].toLowerCase() ||
        ["maple ridge leisure centre", "albion community centre"].includes(first.toLowerCase())
    )) return first;
    return full;
}
function locationKey(location) {
    return locationLabel(location).toLowerCase();
}
function locationOptions(classes) {
    const values = new Map();
    for (const c of classes) {
        const key = locationKey(c.location);
        if (key && !values.has(key)) values.set(key, locationLabel(c.location));
    }
    return [...values].map(([value, label]) => ({value, label}))
        .sort((a, b) => a.label.localeCompare(b.label, "en-CA"));
}
function matchesLocation(c, location) {
    return !location || locationKey(c.location) === location;
}
function filterCalendarClasses(classes, {query = "", source = "", day = "", location = ""}, weekday) {
    const needle = query.trim().toLowerCase();
    return classes.filter(c =>
        (!source || c.source === source) &&
        (!day || weekday(c.start_local) === day) &&
        matchesLocation(c, location) &&
        (!needle || (c.name + " " + c.location).toLowerCase().includes(needle)));
}
if (typeof module !== "undefined" && module.exports) {
    module.exports = {locationLabel, locationKey, locationOptions, matchesLocation, filterCalendarClasses};
}
