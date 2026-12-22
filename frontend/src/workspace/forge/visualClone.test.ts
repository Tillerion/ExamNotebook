// @vitest-environment jsdom
import {expect,test} from "vitest"
import {cloneFlowVisualNode} from "./BookPaginatedReader"
test("snapshot SVG references stay local across roots and copies",()=>{
 const box=document.createElement("div")
 box.id="ordinary"
 box.innerHTML=`<svg id="chart"><style>#chart #a,#ab{fill:#abc;stroke:url('#a')}</style><defs>
 <linearGradient id="a"/><clipPath id="ab"/><marker id="abc"/></defs>
 <use data-testid="live" href="#a" xlink:href="#ab" aria-labelledby="a ab" aria-describedby="abc" style="fill:url('#a');clip-path:url(#ab)" marker-end="url(#abc)"/>
 <use href="other.svg#a"/></svg>`.repeat(2)
 const copy=cloneFlowVisualNode(box)
 expect(copy.querySelector("[data-testid]")).toBeNull()
 expect(copy.id).toBe("")
 const roots=[...copy.querySelectorAll("svg"),cloneFlowVisualNode(box.querySelector("svg")!)]
 expect(new Set(roots.map(s=>s.id)).size).toBe(3)
 for(const svg of roots){
 const [a,b,c]=Array.from(svg.querySelectorAll("defs>*"),n=>n.id)
 const use=svg.querySelector("use")!
 expect(svg.querySelector("style")!.textContent).toContain(`#${svg.id} #${a},#${b}{fill:#abc;stroke:url('#${a}')}`)
 expect(use.getAttribute("href")).toBe("#"+a)
 expect(use.getAttribute("xlink:href")).toBe("#"+b)
 expect(use.getAttribute("aria-labelledby")).toBe(a+" "+b)
 expect(use.getAttribute("aria-describedby")).toBe(c)
 expect(use.getAttribute("style")).toBe(`fill:url('#${a}');clip-path:url(#${b})`)
 expect(use.getAttribute("marker-end")).toBe("url(#"+c+")")
 expect(svg.lastElementChild!.getAttribute("href")).toBe("other.svg#a")
 }
})
