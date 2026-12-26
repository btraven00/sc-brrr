# One R process that runs a module's R stage scripts, unchanged, for the fuser (fuse.py, RHandoff):
# the R side of its in-memory handoff. Started once per fused run, so packages stay loaded.
#   Rscript fuse_worker.R REPLY_FD WRITERS READERS     (names comma-separated; cwd: the module)
# stdin, one command per line, tab-separated:  run <event log> <script> <argv...>  |  flush
# reply on REPLY_FD, one line, tab-separated:  ok|error  <message>  <kept paths>  <served paths>   (paths: |)
local({
  a <- base::commandArgs(TRUE)
  reply_to <- file(paste0("/dev/fd/", a[1]), "w", raw = TRUE)
  writers <- strsplit(a[2], ",")[[1]]
  readers <- strsplit(a[3], ",")[[1]]
  memo <- list(); queue <- list(); served <- character(); argv <- character(); script <- ""

  # force(): R is lazy. The function wrapped must be this one, not whatever the loop below ends on,
  # and the object must be computed now, inside the timed stage, not at the flush.
  writer <- function(real) {
    force(real)
    function(obj, path, ...) {
      force(obj); force(path); list(...)
      memo[[path]] <<- obj
      queue[[length(queue) + 1]] <<- function() real(obj, path, ...)
      invisible(path)
    }
  }
  reader <- function(real) {
    force(real)
    function(path, ...) {
      if (is.null(memo[[path]])) return(real(path, ...))   # an outside input, not a handover
      served <<- union(served, path)
      memo[[path]]
    }
  }
  # obkit's cli_parse() and print_cmdline() read the command line: give them the stage's
  unlockBinding("commandArgs", baseenv())
  assign("commandArgs", function(trailingOnly = FALSE)
    if (trailingOnly) argv else c("Rscript", paste0("--file=", script), "--args", argv), baseenv())
  # a stage's quit() must not end the worker silently
  stop_quit <- function(...) stop("the stage called quit()")

  # Per stage, one environment for what it source()s (deferred writes keep using it) and, inside it,
  # one for the script's own objects, which are freed when the stage ends. Stages get their I/O
  # functions by source()-ing the module's src/: they are wrapped as they arrive.
  run <- function() {
    src <- new.env(parent = globalenv())
    src$source <- function(file, ...) {
      r <- base::source(file, local = src)
      for (n in intersect(c(writers, readers), ls(src)))
        if (is.null(attr(src[[n]], "fused")))
          src[[n]] <- structure((if (n %in% writers) writer else reader)(src[[n]]), fused = TRUE)
      invisible(r)
    }
    src$quit <- src$q <- stop_quit
    src$logger_init <- function(...) invisible(NULL)   # a stage's phases go to the fuser's event log
    stage <- new.env(parent = src)
    for (e in parse(script)) eval(e, stage)
  }
  flush_files <- function() {
    for (write in queue) write()
    memo <<- list(); queue <<- list(); served <<- character()
  }

  input <- file("stdin", "r")
  while (length(line <- readLines(input, 1))) {
    cmd <- strsplit(line, "\t", fixed = TRUE)[[1]]
    msg <- tryCatch({
      if (cmd[1] == "run") {
        if (requireNamespace("obkit", quietly = TRUE)) obkit::logger_init(file = cmd[2])
        script <- cmd[3]; argv <- cmd[-(1:3)]
        run()
      } else flush_files()
      NULL
    }, error = function(e) gsub("[\t\n]+", " ", conditionMessage(e)))
    # Free the ended stage's objects before the next one starts: R collects only when it next needs
    # room, so a dead PCA matrix stayed resident through kNN and clustering (Seurat, 50k: peak 4.9 -> 3.5 GB,
    # same clusters, ~2 % more time). Inside the stage's timing, as the module would do it itself.
    base::gc()
    writeLines(paste(if (is.null(msg)) "ok" else "error", if (is.null(msg)) "" else msg,
                     paste(names(memo), collapse = "|"), paste(served, collapse = "|"), "", sep = "\t"), reply_to)
    flush(reply_to)
  }
})
