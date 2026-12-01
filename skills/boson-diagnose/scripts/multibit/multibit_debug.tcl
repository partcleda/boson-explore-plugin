# Collect what boson knows about multi-bit register banking in this session.
#
# Source it in a boson session that has the flow's Liberty files loaded and the
# compiled design linked: right after `compile`, or after `read_liberty`,
# `read_verilog <compiled netlist>` and `link_design`. It changes nothing: every
# command is a report, and bank_multibit_flops runs with -report_only.
#
#   set mb_out mb_debug        ;# optional; the directory to write (default mb_debug)
#   source <plugin>/skills/boson-diagnose/scripts/multibit/multibit_debug.tcl
#
# Then, outside boson, compare with the Liberty files themselves:
#   multibit_census.py <libs...> --report-lib mb_debug/lib.rpt --boson-log mb_debug/banking.rpt
#
# The reports name library cells and design instances. They stay on your machine;
# see references/multibit-banking.md for what can be shared.
if {![info exists mb_out]} { set mb_out mb_debug }
file mkdir $mb_out
# A rerun must not leave the previous run's per-flop detail beside new reports.
file delete -force $mb_out/banking_detail.txt

# One report per file. A command this boson version does not have is recorded in the
# file and the rest still run. Each file is removed first, so a report that fails
# never leaves an earlier run's text in place.
proc mb_report {file script} {
    global mb_out
    file delete -force $mb_out/$file
    if {[catch {redirect -file $mb_out/$file $script} err]} {
        set fh [open $mb_out/$file a]
        puts $fh "NOT RUN: $err"
        close $fh
        puts "multibit_debug: $file not written in full: $err"
    }
}

# Is banking on, and with which settings? (It is off unless a script turns it on.)
mb_report app_vars.rpt        {report_app_var *multibit*}
# Every cell boson read from the Liberty files (s = sequential, d = dont_use).
mb_report lib.rpt             {report_lib}
# Which cells a set_dont_use of this session or the library itself bans.
mb_report dont_use.rpt        {report_dont_use -verbose}
# How the design's register bits are held today, by cell width.
mb_report inferencing.rpt     {report_multibit_inferencing}
# One row per register: its library cell, bits, clock edge, scan or not.
mb_report sequential.rpt      {report_sequential}
# Every library cell the design uses, with counts and area.
mb_report reference.rpt       {report_reference}
# What banking would do now, without doing it (message SYN-802): the bank widths
# boson can use from the library, the multi-bit cells it cannot use and why, and
# how many flops stay single-bit for each reason.
mb_report banking.rpt         {bank_multibit_flops -report_only}

# SYN-802 names a file that lists every group, every bank and every skipped flop
# with its reason. Keep a copy beside the reports.
if {![catch {open $mb_out/banking.rpt} fh]} {
    set text [read $fh]
    close $fh
    if {[regexp {are listed in '([^']+)'} $text -> detail] && [file exists $detail]} {
        file copy -force $detail $mb_out/banking_detail.txt
    }
}
puts "multibit_debug: reports are in $mb_out/ (start with banking.rpt and inferencing.rpt)"
