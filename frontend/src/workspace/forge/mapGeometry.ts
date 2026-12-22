import type { SimpleMindMapInstance } from "simple-mind-map"
import type { SimpleMindMapNode, SimpleMindMapNodeData } from "./simpleMindMapAdapter"

interface Graphic {
  translate:(x:number,y:number)=>unknown
  transform:(options:{translate:number[];origin:number[]},relative:boolean)=>unknown
}

interface EngineNode {
  getData: () => SimpleMindMapNodeData
  layerIndex: number
  measureCustomNodeContentSize: () => { width: number; height: number }
  group: Graphic & { node: SVGGElement }
  shapeInstance?: {createShape:()=>Graphic}
}

// SVG.js defaults to a center origin even for pure translation. Reading
// getBBox twice per node forces repeated layout of the growing foreignObjects.
// Origin does not affect a translation. Only adapt this reader's own shapes.
function translateFromOrigin(this:Graphic,x:number,y:number) {
  return this.transform({translate:[x,y],origin:[0,0]},true)
}

function useMeasuredTranslations(node:EngineNode) {
  const factory=node.shapeInstance
  if(!factory?.createShape || Object.hasOwn(factory,"createShape"))return
  const create=factory.createShape.bind(factory)
  factory.createShape=()=>{
    const shape=create()
    if(typeof node.group?.transform==="function")node.group.translate=translateFromOrigin
    if(typeof shape?.transform==="function")shape.translate=translateFromOrigin
    return shape
  }
}

type Size = {width:number; height:number}

export function mapTextWidth(width:number,compact:boolean,depth=0) {
  if(!compact)return 360
  const available=Math.round(width/40)*40
  return depth===0 ? Math.min(340,Math.max(210,available*.76))
    : Math.min(depth===1?270:220,Math.max(158,available*.58))
}

// Cache local SVG boxes once per layout. A bounding box alone permits panning
// to a completely empty corner of an asymmetric tree.
export function keepMapVisible(mm:SimpleMindMapInstance,host:HTMLElement) {
  const {view}=mm
  const transform=view.transform.bind(view)
  let boxes:DOMRect[]=[]
  mm.on("node_tree_render_end",()=>{
    boxes=Array.from(host.querySelectorAll<SVGGElement>(".smm-node")).flatMap(node=>{
      const label=node.querySelector("foreignObject")
      if(!label||!node.transform.baseVal.numberOfItems)return []
      const matrix=node.transform.baseVal.getItem(0).matrix
      const box=label.getBBox()
      return [new DOMRect(matrix.e+box.x,matrix.f+box.y,box.width,box.height)]
    })
    view.transform()
  })
  view.transform=()=>{
    const scale=view.scale??1,w=host.clientWidth,h=host.clientHeight
    const inset=Math.min(80,w/4,h/4)
    let distance=Infinity,x=0,y=0
    if(w&&h)for(const box of boxes){
      const dx=Math.min(w-inset-view.x-box.left*scale,Math.max(0,inset-view.x-box.right*scale))
      const dy=Math.min(h-inset-view.y-box.top*scale,Math.max(0,inset-view.y-box.bottom*scale))
      const d=dx*dx+dy*dy
      if(d<distance){distance=d;x=dx;y=dy}
      if(!d)break
    }
    view.x+=x
    view.y+=y
    transform()
  }
}

// One cache per mounted reader. Theme/label changes cannot reuse another reader's text.
export async function prepareLabels(host: HTMLElement, tree: SimpleMindMapNode, compact: boolean,
  cache: Map<string, Size>, layout?:string) {
  const family = getComputedStyle(host).getPropertyValue("--sn-font-serif").trim() || "serif"
  const width=host.clientWidth
  const key = (data: SimpleMindMapNodeData, depth:number) =>
    JSON.stringify([family,layout,mapTextWidth(width,compact,depth),data.fontSize,data.fontWeight,data.text,data.richText,depth,compact])
  const samples = new Map<string, HTMLElement>()
  const batch = document.createElement("div")
  batch.style.cssText = "position:absolute;visibility:hidden;pointer-events:none;inset:0;overflow:hidden"
  function collect({data, children}: SimpleMindMapNode, depth:number) {
    const id = key(data, depth)
    if (!samples.has(id)) {
      const label = document.createElement("div")
      const x = compact ? 8 : depth === 0 ? 22 : depth === 1 ? 17 : 15
      const y = compact ? 9 : depth === 0 ? 12 : 11
      Object.assign(label.style, {
        fontFamily:family, fontSize:data.fontSize+"px", fontWeight:String(data.fontWeight),
        lineHeight:"1.5", color:data.color, boxSizing:"border-box", padding:y+"px "+x+"px",
        width:"max-content", maxWidth:mapTextWidth(width,compact,depth)+2*x+"px",
        whiteSpace:"normal", overflowWrap:"anywhere", textAlign:"center",
      })
      // Only adapter-produced escaped KaTeX markup can take the HTML path.
      if (data.richText) {
        label.innerHTML = data.text
        label.querySelectorAll<HTMLElement>(".sn-mm-math").forEach(el=>{
          el.style.cssText="display:inline-flex;white-space:nowrap;vertical-align:middle;padding:2px"
        })
      } else {
        const p = document.createElement("p")
        p.style.margin="0"
        p.textContent=data.plainText
        label.append(p)
      }
      samples.set(id,label)
      if (!cache.has(id)) batch.append(label)
    }
    children.forEach(child=>collect(child, depth+1))
  }
  collect(tree,0)
  host.append(batch)
  try {
    // Force font discovery once for the entire batch, then read in unscaled CSS pixels.
    void batch.offsetHeight
    await document.fonts.ready
    const sizes = new Map<string,Size>()
    for (const [id,label] of samples) {
      const size = cache.get(id) ?? {
        width:Math.max(label.offsetWidth,label.scrollWidth,
          ...Array.from(label.querySelectorAll<HTMLElement>(".sn-mm-math"),
            math=>math.offsetWidth+2*parseFloat(label.style.paddingLeft)+4))+2,
        height:Math.max(label.offsetHeight,label.scrollHeight)+2,
      }
      sizes.set(id,size)
    }
    for (const [id,label] of samples) {
      const size=sizes.get(id)!
      cache.set(id,size)
      if(cache.size>512) cache.delete(cache.keys().next().value!)
      Object.assign(label.style,{maxWidth:"none", width:size.width+"px", height:size.height+"px"})
    }
    return (node:EngineNode) => {
      const id = key(node.getData(),node.layerIndex)
      const label = samples.get(id)
      if (!label) return null
      // Scope the engine's single-node measurement hook to this read-only node.
      if(compact && samples.size>48)useMeasuredTranslations(node)
      node.measureCustomNodeContentSize = () => sizes.get(id)!
      return label.cloneNode(true)
    }
  } finally {
    batch.remove()
  }
}

export function anchorBranches(mm:SimpleMindMapInstance, host:HTMLElement) {
  // Snapshot numeric translations. SVG matrices themselves are live objects.
  const positions=()=>new Map(Array.from(host.querySelectorAll<SVGGElement>(".smm-node"), g=>{
    const transforms=g.transform.baseVal
    const matrix=transforms.numberOfItems ? transforms.getItem(0).matrix : undefined
    return [g,{x:matrix?.e??0,y:matrix?.f??0}] as const
  }))
  const paths=()=>new Map(Array.from(host.querySelectorAll<SVGPathElement>(".smm-line-container path"),
    line=>[line,line.getAttribute("d")] as const))
  const animations=new Set<Animation>()
  const animate=(el:Element,frames:Keyframe[])=>{
    const animation=el.animate(frames,{duration:210,easing:"ease-out"})
    animations.add(animation)
    animation.onfinish=()=>animations.delete(animation)
  }
  let previous:{nodes:ReturnType<typeof positions>; lines:ReturnType<typeof paths>} | undefined
  let anchor:SVGGElement | undefined
  mm.on("expand_btn_click", value=>{
    for(const animation of animations) animation.cancel()
    animations.clear()
    anchor=(value as EngineNode).group.node
    previous={nodes:positions(),lines:paths()}
  })
  mm.on("node_tree_render_end",()=>{
    if(!previous || !anchor) return
    const {nodes:before,lines}=previous
    previous=undefined
    const after=positions()
    const from=before.get(anchor), to=after.get(anchor)
    if(!from || !to) return
    const dx=from.x-to.x, dy=from.y-to.y
    mm.view.x+=dx*(mm.view.scale??1)
    mm.view.y+=dy*(mm.view.scale??1)
    mm.view.transform()
    if(matchMedia("(prefers-reduced-motion: reduce)").matches || !CSS.supports("d",'path("M0 0 L1 1")')) return
    for(const [node,end] of after){
      const start=before.get(node)
      if(!start) animate(node,[{opacity:0},{opacity:1}])
      else if(start.x!==end.x+dx || start.y!==end.y+dy)
        animate(node,[{translate:(start.x-end.x-dx)+"px "+(start.y-end.y-dy)+"px"},{translate:"0px 0px"}])
    }
    // The engine has already installed the final paths. Interpolate both
    // Bézier endpoints on the node timeline, undoing the camera shift at t=0.
    // Animating presentation only leaves export and engine geometry untouched.
    for(const [line,end] of paths()){
      const start=lines.get(line)
      if(!start) animate(line,[{opacity:0},{opacity:1}])
      else if(end && (start!==end || dx || dy)){
        animate(line,[
          {d:'path("'+start+'")',translate:(-dx)+"px "+(-dy)+"px"},
          {d:'path("'+end+'")',translate:"0px 0px"},
        ])
      }
    }
  })
}
