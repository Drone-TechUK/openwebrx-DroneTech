// Logs in a real browser: beginning a new one, how often, opening a day or some logs as one, across a restart of the
// monitor, and on a phone. It needs Playwright. Run it in this project's folder:
//
//     node tests/log_page.js FOLDER_FOR_SCREENSHOTS
const {chromium}=require('playwright'),{spawn}=require('child_process'),fs=require('fs'),os=require('os'),path=require('path');const out=process.argv[2],P=8551,U=`http://localhost:${P}/`;
const wait=ms=>new Promise(r=>setTimeout(r,ms));let fails=0;const ok=(c,m,x='')=>{console.log((c?'ok   ':'FAIL ')+m,x);if(!c)fails++};const folder=fs.mkdtempSync(path.join(os.tmpdir(),'logs-'));
const start=async()=>{const p=spawn('python3',['-m','linkmonitor','--simulate','--no-browser','--port',String(P),'--logs',folder],{cwd:process.cwd(),stdio:['ignore','pipe','pipe']});for(const s of [p.stdout,p.stderr])s.on('data',d=>{const t=String(d).trim();if(/Error|Traceback/.test(t))console.log('   '+t.slice(0,900))});await wait(1500);return p};
const stop=p=>new Promise(r=>{p.on('exit',r);p.kill('SIGINT');setTimeout(()=>r('did not stop'),9000)});
(async()=>{
 let mon=await start();const b=await chromium.launch(),errs=[],c=await b.newContext({viewport:{width:1440,height:900}});c.on('page',p=>p.on('pageerror',e=>errs.push(e.message)));
 const events=p=>p.evaluate(()=>[...document.querySelectorAll('#events li')].map(x=>x.innerText.replace(/\n/g,' / '))),links=p=>p.evaluate(()=>[...document.querySelectorAll('.link:not([hidden])')].map(x=>x.querySelector('b').textContent+': '+x.querySelector('.state').textContent));
 const p=await c.newPage();await p.goto(U);await wait(20000);
 ok((await events(p)).some(t=>/New link/.test(t)),'the first log has events');await p.click('#mark');await wait(600);ok((await events(p)).some(t=>/Mark 1/.test(t)),'a mark comes back from the monitor');
 const q=await c.newPage();await q.goto(U);await wait(1500);ok((await events(q)).some(t=>t.includes('Mark 1')),'and another page shows it');
 const before=await links(p);await p.click('#newLog');await wait(400);ok(await p.textContent('#newLog')==='Log saved'&&await p.isDisabled('#newLog'),'New log says that it is saved');await wait(900);
 for(const [x,n] of [[p,'the page'],[q,'the other page']]){const e=await events(x);ok(e.some(t=>/New log started/.test(t))&&!e.some(t=>/Mark 1/.test(t)),n+' starts a fresh timeline',e.length+' events')}
 const now=await links(p);ok(before.filter(t=>/On the air/.test(t)).every(t=>now.some(n=>n.split(':')[0]===t.split(':')[0])),'links on the air stay, under the same names',now.join('; '));await q.close();
 // how often
 await p.click('#logs');await wait(700);ok(await p.isChecked('#autoLog')&&await p.inputValue('#every')==='60','a new log every 60 minutes to begin with',await p.textContent('#thisLog'));
 await p.fill('#every','45');await p.press('#every','Enter');await wait(300);await p.uncheck('#autoLog');await wait(900);ok(!/next/.test(await p.textContent('#thisLog')),'or none by itself',await p.textContent('#thisLog'));await p.check('#autoLog');await wait(900);ok(/next/.test(await p.textContent('#thisLog'))&&await p.inputValue('#every')==='45','or every 45',await p.textContent('#thisLog'));
 await p.screenshot({path:out+'/logs_menu.png'});await p.keyboard.press('Escape');ok(await p.isHidden('#logsBox'),'Escape closes the menu');await wait(9000);
 // stop and start again, 5 s later
 ok(await stop(mon)===0,'Ctrl+C stops it');await wait(5000);mon=await start();await wait(16000);
 await p.click('#logs');await wait(700);ok(await p.inputValue('#every')==='45','the 45 minutes are remembered');const boxes=await p.locator('#days input').count();ok(boxes===3,'three logs are listed',(await p.innerText('#days')).replace(/\n/g,' | '));
 let [r]=await Promise.all([c.waitForEvent('page'),p.click('#days a')]);await wait(2500);await r.click('#tabLinks');await wait(400);
 ok(/3 logs as one/.test(await r.textContent('#source')),'the whole day opens as one',await r.textContent('#source'));const names=await links(r);ok(new Set(names.map(t=>t.split(':')[0])).size===names.length,'no two links share a name',names.join('; '));
 ok(names.filter(t=>/^433-SiK-1:/.test(t)).length===1&&await r.evaluate(()=>[...document.querySelectorAll('.link .id')].filter(x=>/Harrier/.test(x.textContent)&&/310/.test(x.textContent)).length)===1,'a registered radio is one link before and after the restart');
 await r.click('#tabEvents');await wait(300);let e=await events(r);ok(e.some(t=>/Nothing recorded for \d+ s/.test(t)),'the time it was not running is in the timeline',e.find(t=>/Nothing recorded/.test(t)));ok(e.some(t=>/Mark 1/.test(t)),'and the mark');
 ok(await r.evaluate(()=>{const f=document.querySelector('.fall'),x=f.getContext('2d').getImageData(0,0,f.width,f.height).data;let n=0;for(let i=0;i<x.length;i+=4)if(Math.max(x[i],x[i+1],x[i+2])-Math.min(x[i],x[i+1],x[i+2])>60)n++;return n>3000}),'links are in colour on the waterfall');await r.screenshot({path:out+'/review.png'});
 await r.locator('#events button',{hasText:'Mark 1'}).click();await wait(1500);ok(await r.evaluate(()=>[...document.querySelectorAll('.band .span')].slice(0,2).every(x=>x.textContent==='4.0 s')),'an event leads to its place');
 // single out a link from its bar
 await r.locator('.whole').first().click();await wait(500);await r.click('#tabLinks');const l=await r.locator('.lanes').first().boundingBox();await r.mouse.click(l.x+l.width*0.12,l.y+5);await wait(400);ok(await r.locator('.link[aria-pressed=true]').count()===1,'a bar singles out its link',await r.locator('.link[aria-pressed=true] b').textContent());await r.screenshot({path:out+'/review_one.png'});
 // the monitor closes what nobody looks at: open more than it keeps, then go on
 for(let i=0;i<7;i++)await fetch(U+'review.json'+new URL(r.url()).search);await r.locator('.in').first().click();await r.locator('.in').first().click();await r.locator('.in').first().click();await wait(2500);ok(await r.isHidden('#failed')&&await r.evaluate(()=>{const f=document.querySelector('.fall'),x=f.getContext('2d').getImageData(Math.round(f.width/2),0,20,f.height).data;const s=new Set();for(let i=0;i<x.length;i+=4)s.add(x[i]);return s.size>10}),'a review that was closed opens again by itself');
 // some logs only
 await p.locator('#days input').nth(0).check();await p.locator('#days input').nth(2).check();ok(await p.textContent('#openLogs')==='Open 2 logs as one','two logs can be joined');[r]=await Promise.all([c.waitForEvent('page'),p.click('#openLogs')]);await wait(2000);ok(/2 logs as one/.test(await r.textContent('#source')),'and open as one',await r.textContent('#source'));
 await r.goto(U+'?logs=2020-01-01 00-00-00 UTC.rflog');await wait(700);ok(/could not be opened/.test(await r.textContent('#failed'))&&await r.isVisible('#toLive'),'a log that is gone is explained',await r.textContent('#failed'));
 // a phone, on the same computer
 const ph=await (await b.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true})).newPage();ph.on('pageerror',x=>errs.push(x.message));await ph.goto(U);await wait(1500);await ph.click('#logs');await wait(700);ok(await ph.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'a phone needs no sideways scrolling');await ph.screenshot({path:out+'/phone_logs.png'});await ph.goto(U+'?day='+new Date().toISOString().slice(0,10));await wait(2000);ok(await ph.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'nor to look back');await ph.screenshot({path:out+'/phone_review.png'});
 ok(!errs.length,'no page errors',errs.join(' | '));ok(await stop(mon)===0,'it stops');await b.close();fs.rmSync(folder,{recursive:true});console.log(fails?fails+' FAILED':'all passed');process.exit(fails?1:0)
})().catch(e=>{console.log(e);process.exit(1)});
