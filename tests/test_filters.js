"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {locationLabel,locationKey,locationOptions,matchesLocation,filterCalendarClasses} = require("../nextfit/static/filters.js");

const weekday = v => v;
const classes = [
 {name:"Pilates",location:"Maple Ridge Leisure Centre - Fitness Studio (MU1) - Maple Ridge Leisure Centre",source:"perfectmind",start_local:"Sunday"},
 {name:"Group Spin",location:"Maple Ridge Leisure Centre - Spin Studio - Maple Ridge Leisure Centre",source:"perfectmind",start_local:"Tuesday"},
 {name:"Pilates",location:"Albion Community Centre - Multi-Use Room #1 - Albion Community Centre",source:"perfectmind",start_local:"Sunday"},
 {name:"Pilates",location:"Demo Fitness Studio",source:"demo",start_local:"Sunday"},
 {name:"Yoga",location:"Demo Spin Studio",source:"demo",start_local:"Wednesday"}
];
test("rooms at a facility share a location option",()=>{
 assert.equal(locationLabel(classes[0].location),"Maple Ridge Leisure Centre");
 assert.equal(locationKey(classes[0].location),locationKey(classes[1].location));
 assert.deepEqual(locationOptions(classes).map(x=>x.label),["Albion Community Centre","Demo Fitness Studio","Demo Spin Studio","Maple Ridge Leisure Centre"]);
});
test("All locations shows every class",()=>{
 assert.deepEqual(classes.filter(c=>matchesLocation(c,"")),classes);
});
test("facility group excludes classes elsewhere without editing occurrence data",()=>{
 const original=JSON.stringify(classes);
 assert.deepEqual(classes.filter(c=>matchesLocation(c,"maple ridge leisure centre")),classes.slice(0,2));
 assert.equal(JSON.stringify(classes),original);
});
test("location combines with source, day, and keyword",()=>{
 assert.deepEqual(filterCalendarClasses(classes,{query:"pilates",source:"perfectmind",day:"Sunday",location:"albion community centre"},weekday),[classes[2]]);
 assert.deepEqual(filterCalendarClasses(classes,{query:"pilates",source:"demo",day:"Sunday",location:"albion community centre"},weekday),[]);
});
test("known prefixes and unfamiliar plain location names are handled",()=>{
 assert.equal(locationLabel("  Maple Ridge Leisure Centre - Room A "),"Maple Ridge Leisure Centre");
 assert.equal(locationLabel("Other centre - Room A"),"Other centre - Room A");
 assert.equal(locationLabel(""),"");
});
test("repeated unfamiliar facility names can be grouped",()=>{
 assert.equal(locationLabel("New Centre - Studio - New Centre"),"New Centre");
});
test("location options are drawn from the current source",()=>{
 assert.deepEqual(locationOptions(classes.filter(c=>c.source==="demo")).map(x=>x.label),["Demo Fitness Studio","Demo Spin Studio"]);
});
