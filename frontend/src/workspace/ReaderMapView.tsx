import {useLayoutEffect,useRef,useState,type ReactNode} from "react"
import {drawReaderMap} from "./readerMap"

export function ReaderMap({node,fallback}:{node:Parameters<typeof drawReaderMap>[1];fallback:ReactNode}){
  const ref=useRef<HTMLDivElement>(null)
  const [failed,setFailed]=useState(false)
  useLayoutEffect(()=>{
    const host=ref.current!
    setFailed(!drawReaderMap(host,node))
    return ()=>host.replaceChildren()
  },[node])
  return <><div ref={ref}/>{failed&&fallback}</>
}
