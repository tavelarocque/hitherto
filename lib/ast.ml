(* The abstract syntax tree the parser will build.

   Every node that an error message might point at carries its source
   location. Nothing here knows about lags or grids being correct: this
   is the program as written, before any checking. *)

type 'a located = { v : 'a; loc : Loc.t }

(* A duration in nanoseconds. Literals are never negative, but a declared
   lag can be, as in `lag -5ms`. *)
type duration = int64

type grid =
  | Event (* irregular ticks *)
  | Bar of duration (* one row every [duration] *)

type ty =
  | TNum
  | TDuration
  | TStream of grid * duration (* grid and declared lag *)
  | TPanel of grid * duration (* one stream for each symbol *)
  | TUniverse of grid * duration (* which symbols count at each time *)

type binop = Add | Sub | Mul | Div

type expr = expr_node located

and expr_node =
  | Number of string (* the literal exactly as written *)
  | Duration of duration
  | Var of string (* a variable, or a mode word such as `trailing` *)
  | Neg of expr
  | Binop of binop * expr * expr
  | Call of string located * expr list

type decl = decl_node located

and decl_node =
  | Input of string located * ty located
  | Let of string located * ty located option * expr
  | Feature of string located * expr
  | Label of string located * expr

type program = decl list
