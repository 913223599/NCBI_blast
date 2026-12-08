import { describe, expect, it } from 'vitest'
import { handleTableCellArrowNavigation } from '../tableKeyboardNav'

function createMatrixTbody(): {
  tbody: HTMLTableSectionElement
  cells: Array<Array<HTMLElement>>
} {
  document.body.innerHTML = ''
  const table = document.createElement('table')
  const tbody = document.createElement('tbody')
  table.appendChild(tbody)
  document.body.appendChild(table)

  const makeRow = (rowId: number, includeDisabledMid = false) => {
    const tr = document.createElement('tr')
    const td1 = document.createElement('td')
    const inText = document.createElement('input')
    inText.type = 'text'
    inText.id = `r${rowId}-text`
    td1.appendChild(inText)

    const td2 = document.createElement('td')
    const sel = document.createElement('select')
    sel.id = `r${rowId}-sel`
    sel.innerHTML = '<option value="a">A</option><option value="b">B</option>'
    if (includeDisabledMid) {
      const dis = document.createElement('input')
      dis.type = 'text'
      dis.disabled = true
      dis.id = `r${rowId}-disabled`
      td2.appendChild(dis)
    }
    td2.appendChild(sel)

    const td3 = document.createElement('td')
    const inNum = document.createElement('input')
    inNum.type = 'number'
    inNum.value = '3'
    inNum.id = `r${rowId}-num`
    td3.appendChild(inNum)

    const td4 = document.createElement('td')
    const inRo = document.createElement('input')
    inRo.type = 'text'
    inRo.readOnly = true
    inRo.id = `r${rowId}-ro`
    const inTail = document.createElement('input')
    inTail.type = 'text'
    inTail.id = `r${rowId}-tail`
    td4.appendChild(inRo)
    td4.appendChild(inTail)

    tr.append(td1, td2, td3, td4)
    tbody.appendChild(tr)
    return [inText, sel, inNum, inTail]
  }

  const row0 = makeRow(0, true)
  const row1 = makeRow(1, false)
  return { tbody, cells: [row0, row1] }
}

function dispatchKey(
  target: HTMLElement,
  key: string,
  extra: Partial<KeyboardEventInit> = {},
): KeyboardEvent {
  const ev = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...extra })
  target.dispatchEvent(ev)
  return ev
}

describe('tableKeyboardNav 表格方向键与回车焦点切换', () => {
  it('1. 文本输入框按 ArrowDown / ArrowUp / Enter 在同列上下行切换，且对 select 放行上下键', () => {
    const { tbody, cells } = createMatrixTbody()
    tbody.addEventListener('keydown', (ev) => {
      handleTableCellArrowNavigation(ev, tbody, { enableEnterDown: true })
    })

    const r0Text = cells[0]![0] as HTMLInputElement
    const r1Text = cells[1]![0] as HTMLInputElement
    const r0Sel = cells[0]![1] as HTMLSelectElement

    r0Text.focus()
    expect(document.activeElement).toBe(r0Text)

    const downEv = dispatchKey(r0Text, 'ArrowDown')
    expect(downEv.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(r1Text)

    const upEv = dispatchKey(r1Text, 'ArrowUp')
    expect(upEv.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(r0Text)

    const enterEv = dispatchKey(r0Text, 'Enter')
    expect(enterEv.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(r1Text)

    // select 内按 ArrowDown / ArrowUp 保留原生下拉选项导航，不切行
    r0Sel.focus()
    const selDown = dispatchKey(r0Sel, 'ArrowDown')
    expect(selDown.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(r0Sel)
  })

  it('2. ArrowLeft / ArrowRight 遵守输入框光标位置并在边界时左右跳格，自动跳过 disabled 与 readonly', () => {
    const { tbody, cells } = createMatrixTbody()
    tbody.addEventListener('keydown', (ev) => {
      handleTableCellArrowNavigation(ev, tbody, { enableEnterDown: true })
    })

    const r0Text = cells[0]![0] as HTMLInputElement
    const r0Sel = cells[0]![1] as HTMLSelectElement
    const r0Num = cells[0]![2] as HTMLInputElement
    const r0Tail = cells[0]![3] as HTMLInputElement

    // 文本中间不跳格，保留格内光标左移/右移
    r0Text.value = 'ABC'
    r0Text.focus()
    r0Text.setSelectionRange(1, 1)
    const midRight = dispatchKey(r0Text, 'ArrowRight')
    expect(midRight.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(r0Text)

    // 光标到达末尾后按 ArrowRight，跳过 disabled 跳入 select
    r0Text.setSelectionRange(3, 3)
    const endRight = dispatchKey(r0Text, 'ArrowRight')
    expect(endRight.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(r0Sel)

    // 继续向右依次进入 number 与 tail（跳过 readonly）
    dispatchKey(r0Sel, 'ArrowRight')
    expect(document.activeElement).toBe(r0Num)
    dispatchKey(r0Num, 'ArrowRight')
    expect(document.activeElement).toBe(r0Tail)

    // 回到左侧
    dispatchKey(r0Tail, 'ArrowLeft')
    expect(document.activeElement).toBe(r0Num)
  })

  it('3. 修饰键与 IME 组合态不触发单元格切换', () => {
    const { tbody, cells } = createMatrixTbody()
    tbody.addEventListener('keydown', (ev) => {
      handleTableCellArrowNavigation(ev, tbody, { enableEnterDown: true })
    })

    const r0Text = cells[0]![0] as HTMLInputElement
    r0Text.focus()
    const shiftDown = dispatchKey(r0Text, 'ArrowDown', { shiftKey: true })
    expect(shiftDown.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(r0Text)

    const imeEnter = dispatchKey(r0Text, 'Enter', { isComposing: true })
    expect(imeEnter.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(r0Text)
  })
})
