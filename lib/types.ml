(* The types the checker computes, and the arithmetic on lags.

   A lag says how long after a row's timestamp its value is really known.
   It is an upper bound: "known by timestamp + lag at the latest". A lag
   of zero or less means the value is safe to use for a decision made at
   that timestamp. *)

type lag =
  | Finite of int64 (* nanoseconds; may be negative *)
  | Future (* no finite bound: the value may depend on any later data *)

type grid =
  | Event (* irregular ticks *)
  | Bar of int64 (* one row every this many nanoseconds *)

(* A stream is one series of rows. A panel is one stream for each
   symbol, all on one grid and with one lag. A universe says which
   symbols count at each time, and has a lag of its own: how long after
   a time the membership at that time is known. *)
type t =
  | Num
  | Duration
  | Stream of grid * lag
  | Panel of grid * lag
  | Universe of grid * lag

(* --- order ---

   Lags are ordered by how late the value is known. Future is later than
   every finite lag. *)

let lag_compare (a : lag) (b : lag) : int =
  match (a, b) with
  | Future, Future -> 0
  | Future, Finite _ -> 1
  | Finite _, Future -> -1
  | Finite x, Finite y -> Int64.compare x y

let lag_le a b = lag_compare a b <= 0
let lag_equal a b = lag_compare a b = 0

(* Combining two values: the result is known only once both are, so it
   takes the later of the two lags. *)
let lag_max a b = if lag_le a b then b else a

let zero = Finite 0L

(* The rule a feature must satisfy. *)
let lag_is_safe l = lag_le l zero

(* --- arithmetic ---

   Adding a delay moves a lag later, and subtracting moves it earlier.
   Both saturate instead of wrapping around, and both saturate in the
   direction that keeps the bound true:

   - past the largest int64, the lag becomes Future, which is a weaker
     claim and so still correct;
   - past the smallest int64, the lag stays at the smallest int64, which
     is later than the true value and so still an upper bound.

   Wrapping would do the opposite: a huge positive lag would turn
   negative and a leak would look safe. *)

let lag_add (l : lag) (d : int64) : lag =
  match l with
  | Future -> Future
  | Finite x ->
      let s = Int64.add x d in
      if Int64.compare d 0L >= 0 then if Int64.compare s x < 0 then Future else Finite s
      else if Int64.compare s x > 0 then Finite Int64.min_int
      else Finite s

let lag_sub (l : lag) (d : int64) : lag =
  match l with
  | Future -> Future
  | Finite x ->
      let s = Int64.sub x d in
      if Int64.compare d 0L >= 0 then
        if Int64.compare s x > 0 then Finite Int64.min_int else Finite s
      else if Int64.compare s x < 0 then Future
      else Finite s

(* --- grids --- *)

let grid_equal (a : grid) (b : grid) : bool =
  match (a, b) with
  | Event, Event -> true
  | Bar x, Bar y -> Int64.equal x y
  | Event, Bar _ | Bar _, Event -> false

(* --- from syntax --- *)

let grid_of_ast : Ast.grid -> grid = function Event -> Event | Bar d -> Bar d

let of_ast : Ast.ty -> t = function
  | TNum -> Num
  | TDuration -> Duration
  | TStream (g, lag) -> Stream (grid_of_ast g, Finite lag)
  | TPanel (g, lag) -> Panel (grid_of_ast g, Finite lag)
  | TUniverse (g, lag) -> Universe (grid_of_ast g, Finite lag)

(* --- printing --- *)

(* As it would be written in a type: "5ms", "-1s", "0s", or "future". *)
let lag_to_string : lag -> string = function
  | Finite ns -> Duration.to_string ns
  | Future -> "future"

(* For messages, where the direction matters: "+5ms", "-1s", "0s". The
   word `future` is quoted there, so it reads as a term and not as
   ordinary prose. *)
let lag_to_signed_string : lag -> string = function
  | Finite ns when Int64.compare ns 0L > 0 -> "+" ^ Duration.to_string ns
  | Finite ns -> Duration.to_string ns
  | Future -> "`future`"

let grid_to_string : grid -> string = function
  | Event -> "event"
  | Bar d -> "bar " ^ Duration.to_string d

let to_string : t -> string = function
  | Num -> "Num"
  | Duration -> "Duration"
  | Stream (g, l) -> Printf.sprintf "Stream[%s, lag %s]" (grid_to_string g) (lag_to_string l)
  | Panel (g, l) -> Printf.sprintf "Panel[%s, lag %s]" (grid_to_string g) (lag_to_string l)
  | Universe (g, l) -> Printf.sprintf "Universe[%s, lag %s]" (grid_to_string g) (lag_to_string l)

(* The word for a type in a message: "a Num", "a Duration", "a stream",
   "a panel", "a universe". *)
let kind_name : t -> string = function
  | Num -> "Num"
  | Duration -> "Duration"
  | Stream _ -> "stream"
  | Panel _ -> "panel"
  | Universe _ -> "universe"
