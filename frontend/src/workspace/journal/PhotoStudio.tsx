import {useEffect,useRef,useState} from "react"
import {SwitchCamera,Ellipsis} from "lucide-react"
import {ChatSheet} from "./ChatSheet"

type Rect = [number,number,number,number]
const full:Rect=[0,0,1,1]

function Thumb({file}:{file:File}){
  const [url,setUrl]=useState("")
  useEffect(()=>{
    const src=URL.createObjectURL(file)
    setUrl(src)
    return ()=>URL.revokeObjectURL(src)
  },[file])
  return url?<img alt="" src={url}/>:null
}

function encode(canvas:HTMLCanvasElement) {
  return new Promise<File>((resolve,reject)=>canvas.toBlob(blob=>blob?
    resolve(new File([blob],"拍照-"+Date.now()+".jpg",{type:blob.type})):reject(),"image/jpeg",.93))
}

export function PhotoStudio({initial,dismiss,confirm,remaining}:{
  initial:File[],dismiss:()=>void,confirm:(files:File[],uploadId:string)=>Promise<File[]|undefined>,remaining:number
}) {
  const video=useRef<HTMLVideoElement>(null)
  const canvas=useRef<HTMLCanvasElement>(null)
  const [files,setFiles]=useState(initial)
  const [index,setIndex]=useState(initial.length-1)
  const [front,setFront]=useState(false)
  const [attempt,retry]=useState(0)
  const [more,setMore]=useState(false)
  const [zoom,setZoom]=useState(1)
  const [angle,rotate]=useState(0)
  const [crop,setCrop]=useState<Rect>(full)
  const start=useRef<number[]>([])
  const [error,fail]=useState("")
  const [ready,enable]=useState(false)
  const [busy,setBusy]=useState(false)
  const alive=useRef(true)
  const [retryBatch,setRetryBatch]=useState<{files:File[],id:string}|null>(null)
  const [uploading,setUploading]=useState(false)
  async function upload(batch:{files:File[],id:string}){
    setUploading(true)
    const remainingFiles=await confirm(batch.files,batch.id)
    if(!alive.current)return
    setUploading(false)
    if(remainingFiles?.length===0){dismiss();return}
    // Keep the exact encoded bytes and batch ID if the acknowledgement was lost.
    const pending=remainingFiles ? {files:remainingFiles,id:crypto.randomUUID()} : batch
    setFiles(pending.files)
    setIndex(0)
    rotate(0)
    setCrop(full)
    setRetryBatch(pending)
  }
  const current=files[index]
  useEffect(()=>{
    alive.current=true
    const dialog=video.current?.closest("dialog")
    const check=()=>{if(dialog?.closest("[hidden],[inert]"))dismiss()}
    const observer=new MutationObserver(check)
    for(let p=dialog?.parentElement;p;p=p.parentElement)observer.observe(p,{attributes:true,attributeFilter:["hidden","inert"]})
    return ()=>{alive.current=false;observer.disconnect()}
  },[])
  useEffect(()=>{
    fail("");enable(false);setCrop(full);setZoom(1);setMore(false)
    if(current){
      let cancelled=false
      createImageBitmap(current).then(bitmap=>{
        try{
          if(cancelled)return
          const c=canvas.current!
          const scale=Math.min(1,4096/Math.max(bitmap.width,bitmap.height))
          c.width=(angle%2?bitmap.height:bitmap.width)*scale
          c.height=(angle%2?bitmap.width:bitmap.height)*scale
          const ctx=c.getContext("2d")!
          ctx.translate(c.width/2,c.height/2)
          ctx.rotate(angle*Math.PI/2)
          ctx.scale(scale,scale)
          ctx.drawImage(bitmap,-bitmap.width/2,-bitmap.height/2)
          enable(true)
        }finally{bitmap.close()}
      }).catch(()=>{if(!cancelled)fail("无法预览，可保留原文件或重新选择")})
      return ()=>{cancelled=true}
    }
    const v=video.current!
    let epoch=0
    const stop=()=>{
      epoch++
      ;(v.srcObject as MediaStream|null)?.getTracks().forEach(t=>t.stop())
      v.srcObject=null
    }
    const resume=async()=>{
      stop();enable(false)
      if(document.hidden)return
      const token=epoch
      try{
        const stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:front?"user":"environment"}},audio:false})
        if(token!==epoch){stream.getTracks().forEach(t=>t.stop());return}
        v.srcObject=stream
        await v.play()
        if(token===epoch){enable(true);fail("")}
      }catch{if(token===epoch){stop();fail("相机未就绪，请重试或使用系统相机")}}
    }
    void resume()
    document.addEventListener("visibilitychange",resume)
    window.addEventListener("pagehide",stop)
    return ()=>{stop();document.removeEventListener("visibilitychange",resume);window.removeEventListener("pagehide",stop)}
  },[current,front,attempt,angle])
  async function save(next:"add"|"submit"|number){
    if(busy)return
    setBusy(true)
    try{
      const output=files.slice()
      if(!current){
        const v=video.current!, c=document.createElement("canvas")
        if(!v.videoWidth)throw Error()
        c.width=v.videoWidth;c.height=v.videoHeight
        c.getContext("2d")!.drawImage(v,0,0)
        output.push(await encode(c))
      }else if(ready && (angle || crop!==full)){
        const src=canvas.current!,c=document.createElement("canvas")
        c.width=Math.max(1,Math.round(src.width*crop[2]));c.height=Math.max(1,Math.round(src.height*crop[3]))
        c.getContext("2d")!.drawImage(src,crop[0]*src.width,crop[1]*src.height,c.width,c.height,0,0,c.width,c.height)
        output[index]=await encode(c)
      }
      if(!alive.current)return
      if(next==="submit"){await upload({files:output,id:crypto.randomUUID()});return}
      setFiles(output);rotate(0);setCrop(full);setIndex(next==="add"?-1:next)
    }catch{fail("图片处理失败，请重试")}
    finally{if(alive.current)setBusy(false)}
  }
  return <ChatSheet className="photo-studio" aria-label="图片处理" dismiss={()=>{if(!uploading)dismiss()}}>
    <header><button type="button" disabled={uploading} onClick={dismiss}>取消</button><strong>{current?"预览":"拍照"}</strong>
      {!current && <button aria-label="更多" type="button" aria-expanded={more} onClick={()=>setMore(!more)}><Ellipsis/></button>}
      {current && <button type="button" disabled={!files.length||busy||uploading||!!current&&!ready&&!error}
        onClick={()=>retryBatch?void upload(retryBatch):void save("submit")}>
        {uploading?"附入中…":retryBatch?"重试附入":"确认附入"} ({files.length})</button>}</header>
    <video hidden={!!current} ref={video} playsInline muted/>
    <div hidden={!current||!ready} className="photo-scroll">
    <div className="photo-image" style={{transform:"scale("+zoom+")",transformOrigin:"0 0"}}>
      <canvas ref={canvas} onPointerDown={e=>{
        if(retryBatch||busy||uploading)return
        e.currentTarget.setPointerCapture(e.pointerId)
        start.current=[e.nativeEvent.offsetX/e.currentTarget.clientWidth,e.nativeEvent.offsetY/e.currentTarget.clientHeight]
      }} onPointerMove={e=>{
        if(!e.currentTarget.hasPointerCapture(e.pointerId))return
        const [x,y]=start.current, rect=e.currentTarget.getBoundingClientRect()
        const a=Math.min(1,Math.max(0,(e.clientX-rect.left)/rect.width)),b=Math.min(1,Math.max(0,(e.clientY-rect.top)/rect.height))
        if(Math.abs(a-x)>.02 && Math.abs(b-y)>.02)setCrop([Math.min(x,a),Math.min(y,b),Math.abs(a-x),Math.abs(b-y)])
      }}/>
      <i style={{left:crop[0]*100+"%",top:crop[1]*100+"%",width:crop[2]*100+"%",height:crop[3]*100+"%"}}>
        {!retryBatch && !busy && !uploading && ["左上","右上","左下","右下"].map((corner,k)=>
          <button key={corner} type="button" aria-label={corner+"裁切点"} className="crop-point"
            style={{left:k%2?"100%":"0%",top:k>1?"100%":"0%"}}
            onPointerDown={e=>{
              e.currentTarget.setPointerCapture(e.pointerId)
              start.current=[crop[0]+(k%2?0:crop[2]),crop[1]+(k>1?0:crop[3])]
            }}
            onPointerMove={e=>{
              if(!e.currentTarget.hasPointerCapture(e.pointerId))return
              const [x,y]=start.current,r=canvas.current!.getBoundingClientRect()
              const a=Math.max(0,Math.min(1,(e.clientX-r.left)/r.width))
              const b=Math.max(0,Math.min(1,(e.clientY-r.top)/r.height))
              if((k%2?a-x:x-a)>.04 && (k>1?b-y:y-b)>.04)setCrop([Math.min(a,x),Math.min(b,y),Math.abs(a-x),Math.abs(b-y)])
            }}/>)}
      </i>
    </div>
    </div>
    {error && <p role="alert">{error}</p>}
    {retryBatch && !uploading && <p role="alert">部分或全部图片未附入，已保留处理结果。请重试或取消。</p>}
    {!retryBatch && <footer>{current?<>
      <input type="range" aria-label="预览缩放" min="1" max="3" step=".1" value={zoom} onChange={e=>setZoom(Number(e.target.value))}/>
      <button type="button" disabled={busy} onClick={()=>{setFiles(files.filter((_,i)=>i!==index));setIndex(-1);rotate(0)}}>重拍</button>
      <button type="button" disabled={!ready||busy} onClick={()=>rotate((angle+1)%4)}>旋转</button>
      <button type="button" disabled={busy} onClick={()=>{rotate(0);setCrop(full);setZoom(1)}}>还原</button>
      <button type="button" disabled={files.length>=remaining||busy} onClick={()=>void save("add")}>继续拍</button>
    </>:<>
      <button type="button" aria-label="切换镜头" disabled={busy} onClick={()=>setFront(!front)}><SwitchCamera/></button>
      <button type="button" aria-label="拍摄" className="shutter" disabled={!ready||busy||files.length>=remaining} onClick={()=>void save(files.length)}/>
      {files.length>0?<button type="button" aria-label="查看上张" disabled={busy} onClick={()=>setIndex(files.length-1)}><Thumb file={files[files.length-1]}/></button>:<span style={{width:48}}/>}
      {error && <button type="button" onClick={()=>retry(attempt+1)}>重试</button>}
      {(error || more) && ["系统相机","选择文件"].map((label,i)=><label key={label}>{label}<input hidden type="file" accept="image/*" capture={i?undefined:"environment"} multiple={!!i} onChange={e=>{
        const picked=Array.from(e.target.files??[])
        if(!picked.length)return
        if(picked.length+files.length>remaining){fail("图片数量超限");return}
        setFiles([...files,...picked]);setIndex(files.length)
      }}/></label>)}
    </>}</footer>}
    {!retryBatch && current && files.length>0 && <footer>{files.map((file,i)=><button type="button" key={i} disabled={busy||i===index} onClick={()=>current?void save(i):setIndex(i)}><Thumb file={file}/>第 {i+1} 张</button>)}</footer>}
  </ChatSheet>
}
