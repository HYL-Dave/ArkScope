import { useEffect, useMemo, useRef, useState } from "react";
import { ExternalLink, Image as ImageIcon, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import type { Nodes } from "mdast";
import type { Components } from "react-markdown";
import type { SASavedText } from "./api";
import { MarkdownView } from "./MarkdownView";
import { SAReviewDetail } from "./SAReviewDetail";
import { SourceAnchor } from "./SourceAnchor";
import { IconButton } from "./ui/Button";
import { saSourceUrl } from "./saSourceUrl";

const parser = unified().use(remarkParse).use(remarkGfm);
type Figure = {index:number; url:string; alt:string; ref?:string; width?:number; height?:number};
type PixelReader = (ref:string)=>Promise<{png:string}>;

function indexMarkdown(raw:string) {
  // These are explicit markers emitted by the capture extension, not guessed captions.
  const source=raw.replace(/\[Image reference unavailable: (?:\\.|[^\]\\])*\]|\[Embedded visual or media not captured\]/g,
    marker=>"![]("+" ".repeat(marker.length-5)+")"); // Keep offsets into the stored Markdown.
  const root=parser.parse(source), definitions=new Map<string,string>();
  const figures=new Map<number,Figure>(), links=new Map<number,{url:string;containsImage:boolean}>();
  function visit(node:Nodes, fn:(n:Nodes)=>void) {
    if("children" in node) for(const child of node.children) visit(child,fn);
    fn(node);
  }
  function destination(n:Extract<Nodes,{url:string}>) {
    const raw=source.slice(n.position?.start.offset,n.position?.end.offset);
    // The capture extension stores an actual DOM href inside <...>. CommonMark
    // entity decoding would change an already serialized query such as "&copy;".
    const captured=n.type==="definition" ? /\]:\s*<(https?:\/\/[^<>\s]+)>/i.exec(raw) :
      /\]\(<(https?:\/\/[^<>\s]+)>(?: "(?:\\.|[^"\\])*")?\)$/i.exec(raw);
    return captured?.[1] ?? n.url;
  }
  visit(root,n=>{if(n.type==="definition" && !definitions.has(n.identifier)) definitions.set(n.identifier,destination(n));});
  function hasImage(n:Nodes):boolean {
    return n.type==="image" || n.type==="imageReference" || ("children" in n && n.children.some(hasImage));
  }
  let ordinal=0;
  visit(root,n=>{
    const pos=n.position?.start.offset;
    if(pos===undefined) return;
    if(n.type==="image" || n.type==="imageReference") {
      const url=n.type==="image"?destination(n):definitions.get(n.identifier)??"";
      figures.set(pos,{index:url ? ordinal++ : -1,url,alt:n.alt??""});
    } else if(n.type==="link" || n.type==="linkReference") {
      links.set(pos,{url:n.type==="link"?destination(n):definitions.get(n.identifier)??"",containsImage:hasImage(n)});
    }
  });
  return {source,figures,links};
}

function publicUrl(url:string) {
  return /^https?:\/\//i.test(url) && !/[\s\\\x00-\x1f\x7f]/.test(url) && saSourceUrl(url) ? url : undefined;
}

export function articleMedia(body:string, images:SASavedText["images"]=[], load?:PixelReader) {
  const original=indexMarkdown(body), cache=new Map<string,Promise<string>>(), saved=new Map(images.map(i=>[i.index,i]));
  const byUrl=new Map<string,Figure[]>(), urls=new Set([...original.links.values()].map(l=>l.url));
  for(const f of original.figures.values()) {
    const local=saved.get(f.index);
    if(local?.url===f.url && load) Object.assign(f,{ref:local.ref,width:local.width,height:local.height});
    const group=byUrl.get(f.url)??[];
    group.push(f); byUrl.set(f.url,group);
  }
  function pixels(ref:string) {
    let value=cache.get(ref);
    if(!value && load) {
      value=load(ref).then(({png})=>{
        if(!png || !/^[A-Za-z0-9+/]+={0,2}$/.test(png)) throw Error("image_unavailable");
        return "data:image/png;base64,"+png;
      });
      cache.set(ref,value);
    }
    return value;
  }
  return {original,byUrl,urls,pixels};
}
type Media=ReturnType<typeof articleMedia>;

function ArticleFigure({figure,media,translation}:{figure:Figure;media:Media;translation:boolean}) {
  const {t}=useTranslation("explore"), anchor=useRef<HTMLSpanElement>(null);
  const [visible,setVisible]=useState(false), [open,setOpen]=useState(false);
  const [src,setSrc]=useState(""), [failed,setFailed]=useState(false);
  const ref=figure.ref, url=publicUrl(figure.url), label=t($=>$.saResearch.viewOriginalImage);
  useEffect(()=>{
    if(translation || !ref || !anchor.current) return;
    if(typeof IntersectionObserver==="undefined"){setVisible(true);return;}
    const observer=new IntersectionObserver(entries=>{
      if(entries.some(e=>e.isIntersecting)){setVisible(true);observer.disconnect();}
    });
    observer.observe(anchor.current);
    return ()=>observer.disconnect();
  },[translation,ref]);
  useEffect(()=>{
    if(!ref || (!visible && !open)) return;
    let active=true;
    void media.pixels(ref)?.then(data=>{if(active)setSrc(data);},()=>{if(active)setFailed(true);});
    return ()=>{active=false;};
  },[media,ref,visible,open]);
  const fallback=url ? <SourceAnchor href={url} className="sa-reader-image-link"><ExternalLink size={14} aria-hidden="true"/>
    {t($=>$.saResearch.openSourceImage)}</SourceAnchor> : <span className="muted">{t($=>$.saResearch.imageNotSaved)}</span>;
  const box=!translation && !failed && ref && figure.width && figure.height ? {
    width:`min(100%, ${figure.width}px, ${24*figure.width/figure.height}rem)`, aspectRatio:`${figure.width}/${figure.height}`,
  } : undefined;
  return <span className={"sa-reader-figure"+(box?" sa-reader-image-box":"")} style={box} ref={anchor} title={figure.alt || undefined}>
    {failed && <span className="muted">{t($=>$.saResearch.localImageFailed)} </span>}
    {!ref || failed ? fallback : <button type="button" className="sa-reader-image-link" aria-label={label} onClick={()=>setOpen(true)}>
      {src && !translation ? <img src={src} alt={figure.alt} onError={()=>setFailed(true)}/> :
        <><ImageIcon size={14} aria-hidden="true"/>{label}</>}
    </button>}
    {open && <SAReviewDetail title={label} onClose={()=>setOpen(false)}>
      <header className="sa-review-header"><h2>{label}</h2>
        <IconButton label={t($=>$.saResearch.closeImage)} icon={<X size={16}/>} onClick={()=>setOpen(false)}/></header>
      {failed ? fallback : src ? <img className="sa-reader-enlarged-image" src={src} alt={figure.alt} onError={()=>setFailed(true)}/> :
        <p role="status">{t($=>$.saResearch.loadingImage)}</p>}
    </SAReviewDetail>}
  </span>;
}

export function SAArticleMarkdown({media,translation,originalSection,imagePositions,partial=false}:{
  media:Media;translation?:string;originalSection?:string;imagePositions?:[number,number][];partial?:boolean}) {
  const {t}=useTranslation("explore"), translating=translation!==undefined;
  const view=useMemo(()=>translation!==undefined ? indexMarkdown(translation) :
    originalSection!==undefined ? indexMarkdown(originalSection) : media.original,[media,translation,originalSection]);
  const {components,missing}=useMemo(()=>{
    const matched=new Map<number,Figure>(), used=new Set<Figure>();
    const positions=imagePositions && new Map(imagePositions);
    for(const [offset,f] of view.figures) {
      if(translating && positions) {
        // Only a locally inserted placeholder at this exact offset can identify a saved figure.
        const original=media.original.figures.get(positions.get(offset) ?? -1);
        if(!f.url && original && !used.has(original)){matched.set(offset,original);used.add(original);}
        continue;
      }
      // An older translation has no position map. Never guess by sequence.
      const peers=media.byUrl.get(f.url);
      const original=!translating ? (view===media.original ? f : peers?.length===1 ? peers[0] : f) :
        peers?.length===1 ? peers[0] : undefined;
      if(original?.url===f.url && (!translating || !used.has(original))){matched.set(offset,original);used.add(original);}
    }
    const components:Components={
      img({node}) {
        const f=matched.get(node?.position?.start.offset??-1);
        return f ? <ArticleFigure figure={f} media={media} translation={translating}/> :
          translating ? null : <span className="muted">{t($=>$.saResearch.imageNotSaved)}</span>;
      },
      a({node,children}) {
        const pos=node?.position?.start.offset??-1, l=view.links.get(pos);
        if(translating || !l || !media.urls.has(l.url) || !publicUrl(l.url)) return <>{children}</>;
        if(l.containsImage) return <>{children} <SourceAnchor href={l.url} className="sa-reader-image-link">
          <ExternalLink size={14} aria-hidden="true"/>{t($=>$.saResearch.attachedImageLink)}</SourceAnchor></>;
        return <SourceAnchor href={l.url}>{children}</SourceAnchor>;
      },
    };
    return {components, missing: translating && !partial ? [...media.original.figures.values()].filter(f=>!used.has(f)) : []};
  },[view,media,translating,imagePositions,partial,t]);
  return <><MarkdownView retained source={view.source} components={components}/>
    {missing.length>0 && <section className="sa-reader-source-images"><h4>{t($=>$.saResearch.originalImages)}</h4>
      <ol>{missing.map((f,i)=><li key={i}><ArticleFigure figure={f} media={media} translation/></li>)}</ol></section>}</>;
}
