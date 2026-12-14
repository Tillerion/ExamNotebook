/**
 * Restricted, deterministic mathematical expression parser & evaluator for interactive learning labs.
 * Strictly zero eval()/Function(); isomorphic with backend/workspace/knowledge/expr_engine.py.
 */

type TokenType = "num" | "ident" | "op" | "lparen" | "rparen" | "comma" | "eof"

interface Token {
  type: TokenType
  value: string
}

const MAX_RESULT_ABS = 1e12
const MAX_EXPONENT_ABS = 64
const MAX_EXPR_CHARS = 180
const MAX_AST_NODES = 72

type Expression = () => number

function checked(value: number): number {
  if (!Number.isFinite(value) || Math.abs(value) > MAX_RESULT_ABS) {
    throw new RangeError("Number out of range")
  }
  return value
}

const OPTIONAL_ARITY: Record<string, readonly number[]> = {
  min: [2, 3],
  max: [2, 3],
  round: [1, 2],
  clamp: [3],
  if_else: [3],
}
const RESERVED = new Set(
  "False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield".split(" "),
)

const BUILTINS: Record<string, number> = {
  pi: Math.PI,
  e: Math.E,
}

const FUNCTIONS: Record<string, (...args: number[]) => number> = {
  abs: (x) => Math.abs(x),
  min: (...args) => Math.min(...args),
  max: (...args) => Math.max(...args),
  sqrt: (x) => (x < 0 ? Number.NaN : Math.sqrt(x)),
  exp: (x) => (Math.abs(x) > 40 ? Number.NaN : Math.exp(x)),
  ln: (x) => (x <= 0 ? Number.NaN : Math.log(x)),
  log: (x) => (x <= 0 ? Number.NaN : Math.log(x)),
  log10: (x) => (x <= 0 ? Number.NaN : Math.log10(x)),
  sin: (x) => Math.sin(x),
  cos: (x) => Math.cos(x),
  tan: (x) => Math.tan(x),
  floor: (x) => Math.floor(x),
  ceil: (x) => Math.ceil(x),
  round: (x, n = 0) => {
    const p = Math.pow(10, Math.max(0, Math.min(6, Math.trunc(n))))
    const scaled = x * p
    const lower = Math.floor(scaled)
    return (scaled - lower >= 0.5 ? lower + 1 : lower) / p
  },
  clamp: (val, lo, hi) => {
    const a = Math.min(lo, hi)
    const b = Math.max(lo, hi)
    return Math.max(a, Math.min(b, val))
  },
  if_else: (cond, a, b) => (cond > 0 ? a : b),
}

function tokenize(expr: string): Token[] | null {
  const tokens: Token[] = []
  let i = 0
  while (i < expr.length) {
    const ch = expr[i]
    if (ch === " " || ch === "\t") {
      i += 1
      continue
    }
    if (/[0-9.]/.test(ch)) {
      let end = i + 1
      while (end < expr.length && /[0-9.]/.test(expr[end])) end += 1
      if (end < expr.length && (expr[end] === "e" || expr[end] === "E")) {
        let expEnd = end + 1
        if (expr[expEnd] === "+" || expr[expEnd] === "-") expEnd += 1
        if (expEnd < expr.length && /[0-9]/.test(expr[expEnd])) {
          while (expEnd < expr.length && /[0-9]/.test(expr[expEnd])) expEnd += 1
          end = expEnd
        }
      }
      tokens.push({ type: "num", value: expr.slice(i, end) })
      i = end
      continue
    }
    if (/[A-Za-z_]/.test(ch)) {
      let end = i + 1
      while (end < expr.length && /[A-Za-z0-9_]/.test(expr[end])) end += 1
      tokens.push({ type: "ident", value: expr.slice(i, end) })
      i = end
      continue
    }
    const two = expr.slice(i, i + 2)
    if (two === "**" || two === "<=" || two === ">=" || two === "==" || two === "!=") {
      tokens.push({ type: "op", value: two })
      i += 2
      continue
    }
    if ("+-*/^<>".includes(ch)) {
      tokens.push({ type: "op", value: ch })
      i += 1
      continue
    }
    if (ch === "(") {
      tokens.push({ type: "lparen", value: ch })
      i += 1
      continue
    }
    if (ch === ")") {
      tokens.push({ type: "rparen", value: ch })
      i += 1
      continue
    }
    if (ch === ",") {
      tokens.push({ type: "comma", value: ch })
      i += 1
      continue
    }
    return null
  }
  tokens.push({ type: "eof", value: "" })
  return tokens
}

export function evaluateSafeExpr(
  expr: string,
  env: Record<string, number>,
): number | null {
  const cleaned = expr.trim()
  if (!cleaned || cleaned.length > MAX_EXPR_CHARS) return null
  const tokens = tokenize(cleaned)
  if (!tokens) return null

  let pos = 0
  const peek = () => tokens[pos] ?? { type: "eof" as const, value: "" }
  const next = () => tokens[pos++]
  let astNodes = 1 // Expression root
  const count = (nodes: number) => {
    astNodes += nodes
    if (astNodes > MAX_AST_NODES) throw new SyntaxError("Expression too complex")
  }
  const expect = (type: TokenType, value?: string) => {
    if (peek().type !== type || (value !== undefined && peek().value !== value)) {
      throw new SyntaxError("Unexpected token")
    }
    next()
  }

  function parseConditional(): Expression {
    const val = parseComparison()
    if (peek().type === "ident" && peek().value === "if") {
      next()
      const cond = parseComparison()
      expect("ident", "else")
      count(1)
      const alt = parseConditional()
      return () => cond() > 0 ? val() : alt()
    }
    return val
  }

  function parseComparison(): Expression {
    const left = parseAddSub()
    const tok = peek()
    if (
      tok.type === "op" &&
      (tok.value === "<" ||
        tok.value === "<=" ||
        tok.value === ">" ||
        tok.value === ">=" ||
        tok.value === "==" ||
        tok.value === "!=")
    ) {
      next()
      count(2)
      const right = parseAddSub()
      return () => {
        const a = left()
        const b = right()
        switch (tok.value) {
          case "<": return Number(a < b)
          case "<=": return Number(a <= b)
          case ">": return Number(a > b)
          case ">=": return Number(a >= b)
          case "==": return Number(Math.abs(a - b) < 1e-9)
          default: return Number(Math.abs(a - b) >= 1e-9)
        }
      }
    }
    return left
  }

  function parseAddSub(): Expression {
    let left = parseMulDiv()
    while (peek().type === "op" && (peek().value === "+" || peek().value === "-")) {
      const op = next().value
      count(2)
      const right = parseMulDiv()
      const previous = left
      left = () => checked(op === "+" ? previous() + right() : previous() - right())
    }
    return left
  }

  function parseMulDiv(): Expression {
    let left = parseUnary()
    while (peek().type === "op" && (peek().value === "*" || peek().value === "/")) {
      const op = next().value
      count(2)
      const right = parseUnary()
      const previous = left
      left = () => {
        const a = previous()
        const b = right()
        if (op === "/" && Math.abs(b) < 1e-12) throw new RangeError("Division by zero")
        return checked(op === "/" ? a / b : a * b)
      }
    }
    return left
  }

  function parsePower(): Expression {
    const base = parsePrimary()
    if (peek().type === "op" && (peek().value === "^" || peek().value === "**")) {
      next()
      count(2)
      const exponent = parseUnary()
      return () => {
        const a = base()
        const b = exponent()
        if (Math.abs(b) > MAX_EXPONENT_ABS) throw new RangeError("Exponent out of range")
        return checked(Math.pow(a, b))
      }
    }
    return base
  }

  function parseUnary(): Expression {
    if (peek().type === "op" && ["+", "-"].includes(peek().value)) {
      const sign = next().value
      count(2)
      const operand = parseUnary()
      return () => sign === "-" ? -operand() : operand()
    }
    return parsePower()
  }

  function parsePrimary(): Expression {
    const tok = peek()
    if (tok.type === "num") {
      next()
      count(1)
      const parsed = Number(tok.value)
      if (!Number.isFinite(parsed) || /^0+\d+$/.test(tok.value) && /[1-9]/.test(tok.value)) {
        throw new SyntaxError("Invalid numeric literal")
      }
      return () => checked(parsed)
    }
    if (tok.type === "ident") {
      next()
      if (RESERVED.has(tok.value)) throw new SyntaxError("Reserved identifier")
      if (peek().type === "lparen") {
        next()
        count(3)
        const args: Expression[] = []
        if (peek().type !== "rparen") {
          args.push(parseConditional())
          while (peek().type === "comma") {
            next()
            if (peek().type === "rparen") break
            args.push(parseConditional())
          }
        }
        expect("rparen")
        if (!Object.prototype.hasOwnProperty.call(FUNCTIONS, tok.value)) throw new SyntaxError("Unknown function")
        const arity = OPTIONAL_ARITY[tok.value] ?? [1]
        if (!arity.includes(args.length)) throw new SyntaxError("Invalid function arity")
        return () => checked(FUNCTIONS[tok.value](...args.map((arg) => arg())))
      }
      count(2)
      if (Object.prototype.hasOwnProperty.call(env, tok.value)) {
        return () => checked(env[tok.value])
      }
      if (Object.prototype.hasOwnProperty.call(BUILTINS, tok.value)) {
        return () => BUILTINS[tok.value]
      }
      throw new SyntaxError("Unknown variable")
    }
    if (tok.type === "lparen") {
      next()
      const inner = parseConditional()
      expect("rparen")
      return inner
    }
    throw new SyntaxError("Expected an operand")
  }

  try {
    const expression = parseConditional()
    expect("eof")
    return expression()
  } catch (error) {
    if (error instanceof SyntaxError || error instanceof RangeError) return null
    throw error
  }
}
