import {WideViewer} from "./WideViewer"
import {WideTools} from "./WideTools"
import {useLayoutEffect,useRef,useState,type ReactNode} from "react"

export function ReadingTable({children}:{children:ReactNode}){
  const host=useRef<HTMLDivElement>(null)
  const [rows,setRows]=useState(false)
  useLayoutEffect(()=>{
    const el=host.current!
    const table=el.querySelector("table")!

    function measure(){
      const first=table.rows[0]?.cells[0]?.offsetWidth ?? 0
      if(!rows && el.clientWidth){
        el.toggleAttribute("data-pin",el.scrollWidth>el.clientWidth+1 && first > 0 && first<=el.clientWidth/3 && el.clientWidth-first>=144)
      }
      const headers=Array.from(table.tHead?.rows[0]?.cells??[],cell=>cell.textContent)
      for(const body of table.tBodies)for(const row of body.rows)for(const cell of row.cells)
        cell.dataset.column=headers[cell.cellIndex] || String(cell.cellIndex+1)
    }
    const observer=typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null
    observer?.observe(el);observer?.observe(table);measure()
    return ()=>observer?.disconnect()
  },[children,rows])
  return <div className="sn-table-block">
    <WideTools always={rows}>
      <WideViewer name="表格">{children}</WideViewer>
      <button type="button" className="table-mode" aria-pressed={rows} onClick={()=>setRows(!rows)}>{rows?"查看原表":"逐行查看"}</button>
    </WideTools>
    <div ref={host} data-rows={rows||undefined} className="sn-markdown-table-scroll" role="region" aria-label="表格" tabIndex={0}>{children}</div>
  </div>
}
