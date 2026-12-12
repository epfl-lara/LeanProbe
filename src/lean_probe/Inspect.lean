/-
LeanProbe proof audit. Run with the project's "lake env lean --run".
Input and output are one JSON record each. No edits to the target or its imports.
-/
import Lean
open Lean Elab

namespace LeanProbe

structure Request where
  file : String
  moduleName : String
  before : String
  declaration : String
  lineOffset : Nat
  name : String
  proofs : Array String
  marker : String
  deriving FromJson

private def checkMessages (msgs : MessageLog) (lineOffset : Nat := 0) : IO Unit := do
  if let some msg := msgs.toList.find? (·.severity == .error) then
    throw <| IO.userError s!"{msg.fileName}:{lineOffset + msg.pos.line}:{msg.pos.column}: {← msg.data.toString}"

/-- Locate the actual right-hand side even if the signature contains let-bindings. -/
private def parse (state : Command.State) (req : Request) (ctx : Parser.InputContext)
    (single : Bool) : IO (Syntax × Syntax × Syntax) := do
  let scope := state.scopes.head!
  let (cmd, pos, msgs) := Parser.parseCommand ctx {
    env := state.env, options := scope.opts, currNamespace := scope.currNamespace,
    openDecls := scope.openDecls } {} {}
  checkMessages msgs req.lineOffset
  if single && !ctx.atEnd pos.pos then
    throw <| IO.userError "Expected a single proof term. Extra commands are forbidden."
  let some decl := cmd.find? fun x =>
    x.getNumArgs == 4 && (x[0].isToken "theorem" || x[0].isToken "lemma") &&
      x[1].isOfKind ``Parser.Command.declId && x[3].isOfKind ``Parser.Command.declValSimple
    | throw <| IO.userError "Expected a theorem or lemma with a simple := proof."
  let id := decl[1][0]
  let body := decl[3][1]
  unless id.getId.toString == req.name && body.getTailPos? == cmd.getTailPos? do
    throw <| IO.userError "Unexpected target or unsupported declaration suffix."
  return (cmd, id, body)

structure Checked where
  info : ConstantInfo
  beats : Nat
  axioms : Array String

private def check (state : Command.State) (ctx : Parser.InputContext) (cmd id : Syntax)
    (lineOffset : Nat) : IO Checked := do
  let frontend : Frontend.State := {commandState := state, parserState := {}, cmdPos := 0}
  let start ← IO.getNumHeartbeats
  let (_, result) ← (Frontend.elabCommandAtFrontend cmd {inputCtx := ctx}).run frontend
  let beats := ((← IO.getNumHeartbeats) - start) / 1000
  checkMessages result.commandState.messages lineOffset
  let inspect : Command.CommandElabM Checked := do
    -- Protected constants are not necessarily accessible by their short name.
    let qualified := state.scopes.head!.currNamespace ++ id.getId
    let n ← if (← getEnv).contains qualified && !state.env.contains qualified then
      pure qualified
    else
      resolveGlobalConstNoOverload id
    let info ← getConstInfo n
    let .thmInfo _ := info | throwError "Target did not introduce a theorem"
    if state.env.contains n then throwError "Target did not introduce a fresh theorem"
    let axioms ← collectAxioms n
    return { info, beats, axioms := axioms.map toString }
  let (checked, _) ← (Frontend.runCommandElabM inspect {inputCtx := ctx}).run result
  return checked

unsafe def inspect (req : Request) (phase : IO.Ref String) : IO Json := do
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let input := Parser.mkInputContext req.before req.file
  phase.set "header"
  let (header, ps, messages) ← Parser.parseHeader input
  let opts := Elab.async.set {} false
  let (env, messages) ← processHeader header opts messages input (mainModule := req.moduleName.toName)
  checkMessages messages
  phase.set "prefix"
  let prior ← IO.processCommands input ps (Command.mkState env {} opts)
  checkMessages prior.commandState.messages
  unless prior.commands.back?.any (·.isOfKind ``Parser.Command.eoi) do
    throw <| IO.userError "Lean stopped before the requested declaration."
  let state := { prior.commandState with messages := {} }
  phase.set "declaration"
  let ctx := Parser.mkInputContext req.declaration req.file
  let (cmd, id, body) ← parse state req ctx false
  let some start := body.getPos? | throw <| IO.userError "Missing proof start"
  let some stop := body.getTailPos? | throw <| IO.userError "Missing proof end"
  let signature := String.Pos.Raw.extract req.declaration 0 start
  let reference ← check state ctx cmd id req.lineOffset
  phase.set "candidates"
  let mut rows := #[]
  for proof in req.proofs do
    let candidate := Parser.mkInputContext (signature ++ proof ++ "\n") req.file
    try
      let (trial, trialId, val) ← parse state req candidate true
      unless val.getPos? == some start do
        throw <| IO.userError "The proof must start at the original body position."
      let result ← check state candidate trial trialId req.lineOffset
      unless reference.info.name == result.info.name &&
          reference.info.levelParams == result.info.levelParams &&
          Expr.equal reference.info.type result.info.type do
        throw <| IO.userError "The proof changed the elaborated declaration."
      rows := rows.push <| Json.mkObj [("heartbeats", toJson result.beats), ("axioms", toJson result.axioms)]
    catch e =>
      rows := rows.push <| Json.mkObj [("error", toJson e.toString)]
  return Json.mkObj [("version", toJson Lean.versionString), ("name", toJson reference.info.name.toString),
    ("signature", toJson signature), ("end", toJson stop.byteIdx), ("rows", toJson rows)]

end LeanProbe

unsafe def main : IO Unit := do
  let json ← IO.ofExcept <| Json.parse (← (← IO.getStdin).getLine)
  let req : LeanProbe.Request ← IO.ofExcept (fromJson? json)
  let phase ← IO.mkRef "setup"
  let value ← try LeanProbe.inspect req phase catch e =>
    pure <| Json.mkObj [("phase", toJson (← phase.get)), ("error", toJson e.toString)]
  IO.println (req.marker ++ value.compress)
