// Only stage_copy.py supplies the inspected body. Persist readiness is a client
// signal. The calling process verifies the actual .esch2 separately.
const target=input.target;
async function unchanged() {
  if ((await eda.sch_Document.waitForAllDocsConsistent())?.ok!==true) return false;
  const doc=await eda.dmt_SelectControl.getCurrentDocumentInfo();
  if (doc?.documentType!==1 || doc.uuid!==target.page || doc.tabId!==target.tab ||
      doc.parentProjectUuid!==target.project ||
      (await eda.dmt_Project.getCurrentProjectInfo())?.uuid!==target.project) return false;
  const source=await eda.sys_FileManager.getDocumentSource();
  return typeof source==="string" && source.includes("\n") && source.slice(source.indexOf("\n"))===input.body;
}
let saved=false, drc=false, persisted=false, step="pre-save-binding";
const hold=reason=>({state:"hold",reason,saved,drc,persisted});
try {
  if (!(await unchanged())) return hold(step);
  step="drc-details";
  const findings=await eda.sch_Drc.check(true,false,true);
  if (!Array.isArray(findings) || findings.length) return hold(step);
  if (!await unchanged()) return hold("changed-after-drc-details");
  step="drc-pass";
  if ((await eda.sch_Drc.check(true,false,false))!==true) return hold(step);
  drc=true;
  if (!await unchanged()) return hold("changed-after-drc");
  step="save";
  saved="unknown";
  const result=await eda.sch_Document.save();
  if (result!==true) {
    if (result===false) saved=false;
    return hold("save-unconfirmed");
  }
  saved=true;
  step="persist";
  const disk=await eda.sch_SourceDocument.waitForPersistReady({projectId:target.project,timeoutMs:45000});
  if (disk?.ok!==true || disk.notApplicable) return hold(step);
  persisted=true;
  if (!await unchanged()) return hold("changed-after-save");
  return {state:"verified",saved,drc,persisted};
} catch (err) {
  return hold(step+"-exception");
}
