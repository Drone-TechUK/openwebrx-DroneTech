// The live page in a real browser, in the awkward cases: one receiver moved between bands, a receiver lost and
// found, the monitor stopped and started, and a phone. It needs Playwright. Run it in this project's folder:
//
//     node tests/live_page.js FOLDER_FOR_SCREENSHOTS
const {chromium}=require('playwright'),{spawn}=require('child_process');const out=process.argv[2],P=8541;
const wait=ms=>new Promise(r=>setTimeout(r,ms));let fails=0;const ok=(c,m,x='')=>{console.log((c?'ok   ':'FAIL ')+m,x);if(!c)fails++};
const run=(...a)=>spawn('python3',['-m',...a],{cwd:process.cwd(),stdio:['ignore','pipe','pipe']});const log=(p,n)=>{for(const s of [p.stdout,p.stderr])s.on('data',d=>{const t=String(d).trim();if(/Error|Traceback/.test(t))console.log('   ['+n+'] '+t.slice(0,600))})};
(async()=>{
 let sim=run('linkmonitor.simulated','8542');log(sim,'sim');await wait(1500);
 let mon=run('linkmonitor','--listen','433=127.0.0.1:8542','--no-browser','--no-logs','--port',String(P));log(mon,'mon');await wait(2500);
 const b=await chromium.launch(),errs=[];const page=async o=>{const c=await b.newContext({viewport:{width:1440,height:900},...o}),p=await c.newPage();p.on('pageerror',e=>errs.push(e.message));await p.goto(`http://localhost:${P}/`);
  p.see=()=>p.evaluate(()=>({count:+document.querySelector('#count').textContent,source:document.querySelector('#source').hidden?'':document.querySelector('#source').textContent,links:[...document.querySelectorAll('.link')].map(x=>x.querySelector('b').textContent+': '+x.querySelector('.state').textContent),bands:Object.fromEntries([...document.querySelectorAll('.band')].map(x=>[x.querySelector('.name').textContent.slice(0,3),{folded:x.classList.contains('folded'),air:x.querySelector('.onair').textContent,move:!x.querySelector('.move').hidden,empty:x.querySelector('.empty').hidden?'':x.querySelector('.empty').textContent}])),events:[...document.querySelectorAll('#events li b')].map(x=>x.textContent),toasts:[...document.querySelectorAll('.toast b')].map(x=>x.textContent)}));return p};
 const p=await page();await wait(5000);let v=await p.see();
 ok(v.bands['433'].air==='2 links on the air'&&!v.bands['433'].folded,'one receiver: 433 MHz is live',v.bands['433'].air);ok(v.bands['868'].folded&&v.bands['868'].move&&v.bands['2.4'].folded&&!v.bands['2.4'].move,'the others are small rows, and only 868 can be listened to',JSON.stringify(v.bands['868']));ok(v.source==='','not called simulated: it is an rtl_tcp like any other');
 await p.screenshot({path:out+'/one.png'});
 // move it
 await p.locator('.band').nth(1).locator('.move').click();await wait(7000);v=await p.see();
 ok(v.bands['868'].air==='1 link on the air'&&!v.bands['868'].folded,'moved to 868 MHz',v.bands['868'].air);ok(v.bands['433'].empty==='The receiver is on another band'&&v.bands['433'].move,'433 MHz says why it is silent',v.bands['433'].empty);ok(v.links.filter(x=>x.startsWith('433')).every(x=>x.endsWith('Off the air'))&&v.count===1,'its links are off the air',v.links.join('; '));
 await p.screenshot({path:out+'/moved.png'});
 await p.locator('.band').nth(0).locator('.move').click();await wait(8000);v=await p.see();
 ok(v.bands['433'].air.startsWith('2 links')||v.bands['433'].air.startsWith('3 links'),'and back',v.bands['433'].air+' | '+v.links.join('; '));ok(!v.toasts.some(t=>t.startsWith('New link 433')),'links that were there all along raise no alert',v.toasts.join('; '));ok(v.events.some(t=>t.startsWith('Nothing received for')),'the gap is in the timeline',v.events.slice(0,9).join('; '));
 // lose the receiver
 sim.kill('SIGKILL');await wait(4500);v=await p.see();ok(/Cannot reach|lost/.test(v.bands['433'].empty)&&v.count===0,'receiver lost: it says so',v.bands['433'].empty);await p.screenshot({path:out+'/lost.png'});
 sim=run('linkmonitor.simulated','8542');log(sim,'sim');await wait(9000);v=await p.see();ok(v.count>=2&&!v.bands['433'].empty,'receiver back: it carries on by itself',v.bands['433'].air);
 // stop the monitor
 mon.kill('SIGINT');const gone=await new Promise(r=>{mon.on('exit',(c,s)=>r(c));setTimeout(()=>r('did not stop'),9000)});ok(gone===0,'Ctrl+C stops it',gone);await wait(1500);v=await p.see();ok(v.source==='The monitor is not running','the page says that the monitor is not running',v.source);
 mon=run('linkmonitor','--listen','433=127.0.0.1:8542','--no-browser','--no-logs','--port',String(P));log(mon,'mon');await wait(8000);v=await p.see();ok(v.source===''&&v.count>=2,'started again: the page follows by itself',v.count+' links');
 // a second look, and a phone
 const q=await page({viewport:{width:390,height:844},isMobile:true,hasTouch:true});await wait(3000);const w=await q.see();ok(w.count===(await p.see()).count,'a second page shows the same',w.count);ok(await q.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'a phone needs no sideways scrolling');await q.screenshot({path:out+'/phone.png'});
 // nobody else may move it
 const r=await fetch(`http://127.0.0.1:${P}/receiver`,{method:'POST',body:'{"receiver":0,"band":"868"}',headers:{Origin:'http://evil.example'}});ok(r.status===403,'another website cannot move the receiver',r.status);
 ok(!errs.length,'no page errors',errs.join(' | '));mon.kill('SIGINT');sim.kill('SIGKILL');await b.close();console.log(fails?fails+' FAILED':'all passed');process.exit(fails?1:0)
})().catch(e=>{console.log(e);process.exit(1)});
