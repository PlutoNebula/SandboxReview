// Data only. Never import a target project, run a preprocessor or compile a template.
'use strict'
const fs = require('node:fs')
const { parse: parseVue } = require('@vue/compiler-sfc')
const { parse: parseTemplate } = require('@vue/compiler-dom')
const { parse: parseSvelte } = require('svelte/compiler')

function extract({ language, text }) {
  const parts = []
  const starts = [0]
  for (let i = 0; i < text.length; i++) if (text[i] === '\n') starts.push(i + 1)
  function line(offset) {
    let l = 0, r = starts.length
    while (l < r) {
      const m = (l+r) >>> 1
      if (starts[m] <= offset) l = m + 1
      else r = m
    }
    return l
  }
  function part(kind, start, code, locals=[], lang='ts') {
    if (code?.trim()) parts.push({kind, line:line(start), code, locals, lang})
  }
  function declare(pattern, start) {
    const names = bindings(pattern)
    for (const name of names) part('local', start, name)
    return names
  }
  function bindings(pattern) {
    if (!pattern) return []
    if (typeof pattern === 'string') return pattern.match(/[\p{L}_$][\p{L}\p{N}_$]*/gu) || []
    if (pattern.type === 'Identifier') return [pattern.name]
    if (pattern.type === 'ObjectPattern') return pattern.properties.flatMap(p => bindings(p.value || p.argument))
    if (pattern.type === 'ArrayPattern') return pattern.elements.flatMap(bindings)
    return bindings(pattern.left || pattern.argument)
  }
  if (language === 'vue') {
    const {descriptor:d, errors} = parseVue(text, {filename:'input.vue', sourceMap:false})
    if (errors.length) throw Error('vue_parse')
    for (const [block,kind] of [[d.script,'script'],[d.scriptSetup,'setup']]) {
      if (!block) continue
      if (block.src || !['ts','js','tsx','jsx',undefined].includes(block.lang)) throw Error('unsupported_script')
      part(kind,block.loc.start.offset,block.content,[],block.lang || 'js')
    }
    if (!d.template) return parts
    if (d.template.src || (d.template.lang && d.template.lang !== 'html')) throw Error('unsupported_template')
    const base = d.template.loc.start.offset
    function walk(node, parent) {
      const props = node.props || []
      let local = parent
      for (const p of props) {
        if (!p.exp) continue
        if (p.name === 'for') {
          const m = p.exp.content.match(/^([\s\S]*?)\s+(?:of|in)\s+([\s\S]+)$/)
          if (m) {
            part('expression',base+p.exp.loc.end.offset-m[2].length,m[2],parent)
            local = [...local, ...declare(m[1],base+p.exp.loc.start.offset)]
          }
        }
        if (p.name === 'slot') local = [...local,...declare(p.exp.content,base+p.exp.loc.start.offset)]
      }
      if (node.tag && (node.tagType === 1 || /^[A-Z]|-/.test(node.tag))) {
        const tag = node.tag.replace(/(^|-)(\w)/g,(_,dash,x)=>x.toUpperCase())
        part('component',base+node.loc.start.offset,tag,local)
      }
      for (const p of props) {
        if (!p.exp || ['for','slot'].includes(p.name)) continue
        part(p.name === 'on' ? 'event' : 'expression',base+p.exp.loc.start.offset,p.exp.content,local)
      }
      if (node.type === 5) part('expression',base+node.content.loc.start.offset,node.content.content,local)
      for (const child of node.children || []) walk(child,local)
    }
    walk(parseTemplate(d.template.content),[])
  } else {
    const d = parseSvelte(text,{modern:true})
    for (const [block,kind] of [[d.module,'module'],[d.instance,'instance']]) {
      if (block) part(kind,block.content.start,text.slice(block.content.start,block.content.end))
    }
    function expr(e,locals,kind='expression') {
      if (e) part(kind,e.start,text.slice(e.start,e.end),locals)
    }
    function walk(n,locals) {
      if (!n) return
      if (n.type === 'EachBlock') {
        expr(n.expression,locals)
        walk(n.body,[...locals,...declare(n.context,n.context?.start ?? n.start),...declare(n.index,n.start)])
        walk(n.fallback,locals)
        return
      }
      if (n.type === 'AwaitBlock') {
        expr(n.expression,locals)
        walk(n.pending,locals)
        walk(n.then,[...locals,...declare(n.value,n.value?.start ?? n.start)])
        walk(n.catch,[...locals,...declare(n.error,n.error?.start ?? n.start)])
        return
      }
      if (n.type === 'SnippetBlock') {
        walk(n.body,[...locals,...n.parameters.flatMap(p => declare(p,p.start))])
        return
      }
      if (n.type === 'Component') part('component',n.start,n.name,locals)
      expr(n.expression,locals)
      expr(n.test,locals)
      for (const a of n.attributes || []) {
        if (a.type === 'LetDirective') {
          locals=[...locals,...declare(a.expression || a.name,a.start)]
          continue
        }
        const kind = a.type === 'OnDirective' || /^on\w+/.test(a.name) ? 'event' : 'expression'
        expr(a.expression,locals,kind)
        for (const token of [].concat(a.value || [])) expr(token.expression,locals,kind)
      }
      for (const child of n.nodes || []) {
        if (child.type === 'ConstTag') {
          for (const decl of child.declaration.declarations) {
            expr(decl.init,locals)
            locals = [...locals,...declare(decl.id,decl.id.start)]
          }
        } else walk(child,locals)
      }
      for (const key of ['fragment','consequent','alternate','body']) walk(n[key],locals)
    }
    walk(d.fragment,[])
  }
  return parts
}

// On Linux a piped fd 0 may be non-blocking, making readFileSync(0) throw EAGAIN.
// /dev/stdin reopens the same pipe as a blocking descriptor; Windows keeps fd 0.
const inputPath = process.platform === 'win32' ? 0 : '/dev/stdin'
for (const input of JSON.parse(fs.readFileSync(inputPath,'utf8'))) {
  try {
    process.stdout.write(JSON.stringify({parts:extract(input)}) + '\n')
  } catch (err) {
    process.stdout.write(JSON.stringify({error:['vue_parse','unsupported_script','unsupported_template'].includes(err.message)
      ? err.message : 'component_parse'}) + '\n')
  }
}
