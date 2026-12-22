// Embedded verbatim (after type stripping) into the network-free reader.
type Branch={label:string;children:Branch[]}
export function drawReaderMap(parent:HTMLElement,root:Branch){
  const ns="http://www.w3.org/2000/svg"
  const svg=document.createElementNS(ns,"svg")
  function append(tag:string,attrs:Record<string,string|number>){
    const el=document.createElementNS(ns,tag)
    for(const [key,value] of Object.entries(attrs))el.setAttribute(key,String(value))
    svg.append(el)
    return el
  }
  type NodeBox={x:number;y:number;lines:string[];depth:number;children:NodeBox[]}
  const levels:number[]=[]
  let count=0,left=0
  function layout(branch:Branch,depth:number):NodeBox{
    if(++count>800 || depth>48 || branch.label.length>180)throw Error()
    const lines=branch.label.match(/.{1,6}/gu)||[""]
    levels[depth]=Math.max(levels[depth]||0,lines.length*19+20)
    const children=branch.children.map(n=>layout(n,depth+1))
    const x=children.length?(children[0].x+children[children.length-1].x)/2:(left+=108)-54
    return {x,y:0,depth,lines,children}
  }
  let tree
  try{tree=layout(root,0)}catch{return false}
  const height=levels.reduce((a,b)=>a+b+44,0)
  svg.setAttribute("width",String(left))
  svg.setAttribute("height",String(height))
  svg.setAttribute("role","img")
  svg.setAttribute("aria-label","思维导图 · "+root.label)
  svg.style.cssText="display:block;margin:auto;max-width:none;flex:none"
  function render(node:NodeBox,y:number){
    const {x,depth,lines}=node
    const h=levels[depth],next=y+h+44
    for(const child of node.children){
      const middle=next-22
      append("path",{d:"M"+x+" "+(y+h)+" C"+x+" "+middle+" "+child.x+" "+middle+" "+child.x+" "+next,
        fill:"none",stroke:"#599e91","stroke-width":2.25})
      render(child,next)
    }
    append("rect",{x:x-49,y,width:98,height:h,rx:11,fill:depth===0?"#11675b":depth===1?"#c0e6dc":"#eef7f4",
      stroke:depth?"#599e91":"#11675b"})
    lines.forEach((line,i)=>{
      const t=append("text",{x,y:y+h/2+(i-(lines.length-1)/2)*19+5,"text-anchor":"middle",
        fill:depth?"#153e38":"white","font-size":14,"font-family":"system-ui","font-weight":depth<2?650:500})
      t.textContent=line
    })
  }
  render(tree,8)
  parent.style.overflow="auto"
  parent.style.maxWidth="100%"
  parent.append(svg)
  return true
}
