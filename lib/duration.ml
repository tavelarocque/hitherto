(* Durations are whole nanoseconds in an int64. This module turns one
   back into source text. *)

let units =
  [ ("min", 60_000_000_000L);
    ("s", 1_000_000_000L);
    ("ms", 1_000_000L);
    ("us", 1_000L);
    ("ns", 1L) ]

(* The canonical spelling: the largest unit that divides the value
   exactly, so 60000000000 prints as "1min" and 1500000000 as "1500ms".
   Zero prints as "0s". A negative value keeps its sign: "-5ms". *)
let to_string (ns : int64) : string =
  if Int64.equal ns 0L then "0s"
  else
    let unit_name, per =
      List.find (fun (_, per) -> Int64.equal (Int64.rem ns per) 0L) units
    in
    Printf.sprintf "%Ld%s" (Int64.div ns per) unit_name
