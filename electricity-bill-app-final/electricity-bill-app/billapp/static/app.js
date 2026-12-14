"use strict";
const $=id=>document.getElementById(id);
const keys=["full_name","address","postal_code","city","supply_number"];
let previewUrl=null, submissionId=crypto.randomUUID(), busy=false, submitted=false;
const noteNames={full_name:"Ονοματεπώνυμο",address:"Διεύθυνση",postal_code:"ΤΚ",city:"Πόλη",supply_number:"Αριθμός παροχής"};
function resetFields(){
  $("form").reset();
  keys.forEach(k=>{$(k).value="";$("e-"+k).textContent="";});
  for(const id of ["notes","metrics"]){$(id).hidden=true;$(id).textContent="";}
  $("receipt").textContent=""; submissionId=crypto.randomUUID(); submitted=false;
}
function status(message,error=false){$("status").textContent=message;$("status").className=error?"error":"muted";}
function setBusy(value){busy=value;$("file").disabled=value;$("reset").disabled=value;$("extract").disabled=value||!$("file").files.length||submitted;$("submit").disabled=value||submitted;keys.forEach(k=>$(k).disabled=value||submitted);$("reviewed").disabled=value||submitted;}
function showPreview(f){
  if(previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl=null;$("preview").replaceChildren();$("preview").hidden=!f;
  if(!f)return;
  if(!/\.(pdf|jpe?g|png)$/i.test(f.name))return;
  previewUrl=URL.createObjectURL(f);
  const link=document.createElement("a");link.href=previewUrl;link.target="_blank";link.rel="noopener noreferrer";link.textContent="Προβολή πρωτότυπου σε νέα καρτέλα";$("preview").append(link);
  if(/\.(jpe?g|png)$/i.test(f.name)){const img=document.createElement("img");img.src=previewUrl;img.alt="Προεπισκόπηση λογαριασμού";$("preview").append(img);}
}
$("file").addEventListener("change",()=>{resetFields();const f=$("file").files[0];$("filename").textContent=f?f.name:"";showPreview(f);setBusy(false);status(f?"Έτοιμο για εξαγωγή.":"Επιλέξτε αρχείο ή συμπληρώστε χειροκίνητα.");});
$("reset").addEventListener("click",()=>{$("file").value="";$("filename").textContent="";showPreview(null);resetFields();setBusy(false);status("Νέα φόρμα — επιλέξτε αρχείο ή συμπληρώστε χειροκίνητα.");});
keys.forEach(k=>$(k).addEventListener("input",()=>{$("reviewed").checked=false;}));
function showMetrics(m){
  if(!m)return;
  $("metrics").hidden=false;$("metrics").textContent=
    "Μοντέλο: "+m.model_requested+"\nΧρόνος API: "+(m.api_latency_seconds??"–")+" s\nTokens εισόδου / εξόδου: "+(m.input_tokens??"–")+" / "+(m.output_tokens??"–")+"\nΕκτίμηση τιμολόγησης: "+(m.cost===null?"μη διαθέσιμη":Number(m.cost.eur).toFixed(6)+" €");
}
async function responseJson(r){
  let d;try{d=await r.json();}catch{throw new Error("Μη έγκυρη απάντηση διακομιστή.");}
  if(!r.ok){showMetrics(d.metrics); const e=Array.isArray(d.detail)?d.detail.map(x=>x.msg).join(" · "):d.error;throw new Error(e||"Αποτυχία αιτήματος.");} return d;
}
$("extract").addEventListener("click",async()=>{
  const f=$("file").files[0];if(!f||busy||submitted)return;
  if(keys.some(k=>$(k).value)&&!window.confirm("Η νέα εξαγωγή θα αντικαταστήσει τα τρέχοντα πεδία. Συνέχεια;"))return;
  $("reviewed").checked=false;status("Εξαγωγή σε εξέλιξη…");setBusy(true);
  const fd=new FormData();fd.append("file",f);
  try{
    const d=await responseJson(await fetch("/api/extract",{method:"POST",body:fd}));
    for(const k of keys){$(k).value=d.fields[k]||"";const e=d.evidence[k];$("e-"+k).textContent=e?.text?("Σελ. "+(e.page??"–")+" · "+e.text):"Δεν βρέθηκε — συμπληρώστε χειροκίνητα.";}
    $("notes").hidden=false;$("notes").textContent=["Απαιτείται έλεγχος όλων των στοιχείων.",...d.notes.map(n=>Object.keys(noteNames).reduce((s,k)=>s.replace(k,noteNames[k]),n))].join("\n");
    showMetrics(d.metrics);status("Η εξαγωγή ολοκληρώθηκε. Επιβεβαιώστε τις τιμές.");
  }catch(e){status(e.message+" Μπορείτε να συμπληρώσετε χειροκίνητα.",true);}
  finally{setBusy(false);}
});
$("form").addEventListener("submit",async e=>{
  e.preventDefault();if(busy||submitted||!$("reviewed").checked)return;
  const fields=Object.fromEntries(keys.map(k=>[k,$(k).value]));
  setBusy(true);$("receipt").textContent="Υποβολή…";
  try{const d=await responseJson(await fetch("/api/submit",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({submission_id:submissionId,reviewed:true,fields})}));submitted=true;$("receipt").className="success";$("receipt").textContent="Αποθηκεύτηκε τοπικά · ID: "+d.id;}
  catch(err){$("receipt").className="error";$("receipt").textContent=err.message;}
  finally{setBusy(false);}
});
