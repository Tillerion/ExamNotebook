import dataCover from "./course-data.svg"

export function CourseArt({ title }: { title: string }) {
  if (/数据|编程|计算机|软件|算法|信息系统|sql|python|database/i.test(title)) {
    return <img className="sn-course-art" alt="" src={dataCover} />
  }
  const graph = /数学|代数|几何|微积分|物理|统计|概率|经济|函数|math/i.test(title)
  return <svg className="sn-course-art" aria-hidden="true" viewBox="0 0 348 208"
    stroke="currentColor" fill="none" strokeWidth="1.7" strokeLinejoin="round" strokeLinecap="round">
    <g opacity=".09">{Array.from({length: 11}, (_, i) =>
      <path key={i} d={`M${34+i*16} ${101-i*8}l144 80M${34+i*16} ${101+i*8}l144 -80`}/>)}</g>
    <path d="M37 116l131 69 137-75-121-61Z" fill="currentColor" opacity=".13"/>
    <path d="M53 107v14l111 57 119-67V96" fill="var(--sn-paper)"/>
    <path d="M53 107l113 54 117-65-108-50Z" fill="currentColor"/>
    {graph ? <g>
      <path d="M84 97V34l98 41 84-50v65l-84 51Z" fill="var(--sn-paper)"/>
      <path d="M182 75v66m0-14 70-42m-140 4 70 38" opacity=".5"/>
      <path d="M97 62c32 58 59 1 89 29s53 5 70-47" stroke="#da792c" strokeWidth="3"/>
      <circle cx="186" cy="91" r="4" fill="#da792c" stroke="none"/>
    </g> : <g>
      <path d="M65 92l96 57q8-23 110-57l-96-53q-68 17-87 24Z" fill="var(--sn-paper)"/>
      <path d="M65 92l22-58q35-7 100 28l84 30q-83 15-110 57Q116 89 65 92Z" fill="var(--sn-paper)"/>
      <path d="M161 149l26-87M98 51q29 0 69 22M95 62q23-2 68 25M94 74q25 3 55 21" opacity=".65"/>
      <path d="M217 109l-39 51 13-4 3 12 40-65" fill="#eb934d" stroke="none"/>
    </g>}
    <path d="M44 56h14m-7-7v14m228 74h12m-6-6v12"/>
    <circle cx="295" cy="56" r="6" fill="#e89142" stroke="none"/>
  </svg>
}
