let%expect_test "version" =
  print_endline Hitherto.Version.version;
  [%expect {| 0.2.0 |}]
