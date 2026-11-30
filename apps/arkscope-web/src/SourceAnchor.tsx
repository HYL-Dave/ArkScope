import { useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

/** href has been validated at the source boundary. Keep native link and copy
 * semantics in browsers; Electron returns the desktop handler's result. */
export function SourceAnchor({href,children,className}:{href:string;children:ReactNode;className?:string}) {
  const {t}=useTranslation("explore"), busy=useRef(false), [outcome,setOutcome]=useState("");
  return <><a href={href} className={className} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer"
    onClick={e=>{
      if(!window.arkscope?.openSource)return;
      e.preventDefault();
      if(busy.current)return;
      busy.current=true; setOutcome("");
      void window.arkscope.openSource(href).then(setOutcome).catch(()=>setOutcome("unavailable")).finally(()=>{busy.current=false;});
    }}>{children}</a>
    {outcome==="unavailable" && <span role="alert">{t($=>$.saResearch.openFailed)}</span>}
    {outcome==="cancelled" && <span role="status">{t($=>$.saResearch.openCancelled)}</span>}</>;
}
