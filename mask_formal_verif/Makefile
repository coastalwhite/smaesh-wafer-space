SHELL        := /bin/bash
.ONESHELL:
.DELETE_ON_ERROR:
.SHELLFLAGS  := -eo pipefail -c

# which netlist the checks run on:
#   pre   the pre-layout (synthesis) netlist NETLIST, hierarchical as it is
#   post  the post-layout netlist FINAL (flat), with the hierarchy of NETLIST
#         put back by reconstruct_hierarchy.py; NETLIST must come from the same LibreLane run
STAGE      ?= post
NETLIST    ?= ../librelane/runs/RUN_*/06-yosys-synthesis/chip_top.nl.v
FINAL      ?= ../librelane/runs/RUN_*/final/nl/chip_top.nl.v
REHIER     ?= reconstruct_hierarchy.py
# top module of the netlist
TOP        ?= chip_top
ifeq ($(filter pre post,$(STAGE)),)
$(error STAGE must be pre or post, not '$(STAGE)')
endif
# the input netlists must exist (otherwise the gadget list cannot be made and
# make only reports a missing rule for the first gadget target)
ifeq ($(filter clean distclean,$(MAKECMDGOALS)),)
ifeq ($(wildcard $(NETLIST)),)
$(error NETLIST=$(NETLIST) not found: set NETLIST to the synthesis netlist, e.g. NETLIST=.../06-yosys-synthesis/chip_top.nl.v)
endif
ifeq ($(STAGE),post)
ifeq ($(wildcard $(FINAL)),)
$(error STAGE=post: FINAL=$(FINAL) not found: set FINAL to the post-layout netlist of the same run, e.g. FINAL=.../final/nl/chip_top.nl.v)
endif
endif
endif
# all work files of a stage go into pre/ or post/
W          := $(STAGE)/
PRE_CONV   := $(patsubst %.v,%,$(patsubst %.nl.v,%,$(NETLIST))).conv.v
POST_CONV  := post/$(TOP).post.conv.v
CONVNETV   ?= convert_netlist_verif.py
PYTHON     ?= python3
YOSYS      ?= yosys
SILVER_DIR ?= ../../SILVER
GADGETS    ?= MSKg4mul_hpc3 MSKg16mul_hpc3
# threads per SILVER run; keep 1 with make -j (SILVER's BDD workers spin on every core)
SILVER_CORES ?= 8
# BDD node table size for SILVER (bytes); raise it for second-order gadgets if needed
SILVER_MEMORY ?= 8589934592

# MATCHI
MATCHI_DIR  ?= ../../matchi
# extra MATCHI options, e.g. --no-check-transitions (glitch-robust PINI only)
MATCHI_FLAGS ?=
# smaesh-wafer-space checkout (cocotb/, ip/SMAesH for the KAT files, ws_ip models)
PROJECT     ?= ..
PDK_ROOT    ?= $(PROJECT)/gf180mcu
PDK         ?= gf180mcuD
SCL_MODELS  ?= $(PDK_ROOT)/$(PDK)/libs.ref/gf180mcu_fd_sc_mcu7t5v0/verilog/gf180mcu_fd_sc_mcu7t5v0.v \
               $(PDK_ROOT)/$(PDK)/libs.ref/gf180mcu_fd_sc_mcu7t5v0/verilog/primitives.v
IO_MODELS   ?= $(PDK_ROOT)/$(PDK)/libs.ref/gf180mcu_fd_io/verilog/gf180mcu_fd_io.v
IP_MODELS   ?= $(wildcard $(PROJECT)/ip/gf180mcu_ws_ip__*/vh/*.v)
MATCHI_TB   ?= matchi_tb.py
# wafer.space slot of the design (as SLOT in the project Makefile; decides the
# pad counts in chip_top_wrapper.v and must match the netlist)
SLOT        ?= 1x0p5
# where chip_top sits in the testbench (cocotb/chip_top_wrapper.v), and the
# reset after which the VCD starts
TB_CHIP     ?= chip_top_wrapper.chip
TB_RESET    ?= chip_top_wrapper.rst_n
# the smaesh_hpc instances in $(TOP)
CORES       ?= i_chip_core.driver.aes_core_m2 i_chip_core.driver.aes_core_m3

CONV   := $(if $(filter post,$(STAGE)),$(POST_CONV),$(PRE_CONV))
SILVER := $(abspath $(SILVER_DIR))
MATCHI := $(abspath $(MATCHI_DIR))/matchi/target/release/matchi
# aes_core_m2 -> i_chip_core.driver.aes_core_m2, ...
CORE_NAMES := $(foreach c,$(CORES),$(lastword $(subst ., ,$(c))))
$(foreach c,$(CORES),$(eval CORE_$(lastword $(subst ., ,$(c))) := $(c)))
export YOSYS

.PHONY: all convert list summary clean distclean matchi equiv
all: summary
convert: $(CONV)
list: $(W)gadgets.mk

# 1. whole netlist -> primitive netlist (hierarchy kept, formally checked)
$(PRE_CONV): $(NETLIST) $(CONVNETV)
	$(PYTHON) $(CONVNETV) $(NETLIST)

$(POST_CONV): post/$(TOP).post.v $(CONVNETV)
	$(PYTHON) $(CONVNETV) $<

# 0. post-layout: hierarchy back into the flat post-layout netlist, then proof
#    that flattening the result gives the post-layout netlist again (same
#    cells, sizes and connectivity; buffers place-and-route inserted or
#    removed as wires, tie cells as constants)
post/$(TOP).post.v: $(NETLIST) $(FINAL) $(REHIER)
	@mkdir -p post
	$(YOSYS) -q -p "read_verilog $(NETLIST); write_json post/synth.json"
	$(PYTHON) $(REHIER) build post/synth.json $(FINAL) $@.tmp | tee post/rehier.log
	$(YOSYS) -q -p "read_verilog $@.tmp; hierarchy -top $(TOP); flatten; write_json post/flat.json"
	$(PYTHON) $(REHIER) check $(FINAL) post/synth.json post/flat.json | tee -a post/rehier.log
	rm -f post/flat.json
	mv $@.tmp $@

# every module of the post-layout netlist against the same module before
# layout (needs both conversions; independent of STAGE)
post/equiv.log: $(PRE_CONV) $(POST_CONV) $(REHIER)
	$(PYTHON) $(REHIER) equiv $(PRE_CONV:.v=.json) $(POST_CONV:.v=.json) $(YOSYS) > $@.tmp || { tail -n 20 $@.tmp >&2; exit 1; }
	mv $@.tmp $@

equiv: post/equiv.log
	@tail -n 1 $<

# 2. numbered list of all gadget instances:  IDS += <type>_NN,  NAME_<type>_NN := <module>
#    ('$' in the uniquified names is written as '$$' for make)
$(W)gadgets.mk: $(CONV) Makefile
	@mkdir -p $(W)
	: > $@.tmp
	for t in $(GADGETS); do
	  sed -n "s/^module \\\\\($$t\\\$$[^ ]*\) .*/\1/p" $< | awk -v t="$$t" \
	    '{ gsub(/\$$/, "$$$$"); printf "IDS += %s_%02d\nNAME_%s_%02d := %s\n", t, NR-1, t, NR-1, $$0 }' >> $@.tmp
	done
	mv $@.tmp $@
	echo "$$(grep -c '^IDS' $@) gadget instances listed in $@"

# (the MATCHI targets need neither list)
ifeq ($(filter clean distclean list convert matchi $(W)matchi/% equiv post/$(TOP).post.v post/equiv.log $(PRE_CONV) $(POST_CONV),$(MAKECMDGOALS)),)
-include $(W)gadgets.mk
endif

LOGS := $(IDS:%=$(W)gadgets/%.silver.log)

$(W)gadgets:
	mkdir -p $@

# 3. the instance's module and, recursively, every module it instantiates
$(W)gadgets/%.hier.v: $(CONV) $(W)gadgets.mk | $(W)gadgets
	@todo='$(NAME_$*)'; done_list=""; : > $@.tmp
	[ -n "$$todo" ] || { echo "unknown gadget id $*" >&2; exit 1; }
	while [ -n "$$todo" ]; do
	  set -- $$todo; [ $$# -gt 0 ] || break
	  m=$$1; shift; todo="$$*"
	  case " $$done_list " in *" $$m "*) continue;; esac
	  done_list="$$done_list $$m"
	  re=$$(printf '%s' "$$m" | sed 's/[][\.$$*^/]/\\&/g')
	  sed -n "/^module \\\\$$re (/,/^endmodule/{p;/^endmodule/q}" $< > $@.mod
	  [ -s $@.mod ] || { echo "module $$m not found in $<" >&2; exit 1; }
	  cat $@.mod >> $@.tmp
	  todo="$$todo $$(sed -n 's/^  \\\([^ ]*\)  *[^ ]*  *($$/\1/p' $@.mod | sort -u | tr '\n' ' ')"
	done
	rm -f $@.mod; mv $@.tmp $@

# 4. one flat module named after the ID, plain identifiers
$(W)gadgets/%.flat.v: $(W)gadgets/%.hier.v
	@sed -E '1s/^module \\[^ ]+ /module $* /' $< > $@.top.v
	printf '%s\n' \
	  '(* blackbox *) module BUF (input A, output Y); endmodule' \
	  '(* blackbox *) module NOT (input A, output Y); endmodule' \
	  '(* blackbox *) module AND (input A, input B, output Y); endmodule' \
	  '(* blackbox *) module OR  (input A, input B, output Y); endmodule' \
	  '(* blackbox *) module XOR (input A, input B, output Y); endmodule' \
	  '(* blackbox *) module DFF (input C, input D, output Q); endmodule' > $@.prims.v
	$(YOSYS) -q -p "read_verilog -lib $@.prims.v; read_verilog $@.top.v; \
	  hierarchy -top $*; flatten; \
	  rename -hide c:* w:* i:* o:* %u %d; opt_clean -purge; \
	  rename -enumerate -pattern n% w:*; rename -enumerate -pattern g% c:*; \
	  write_verilog -noattr -noexpr $@.yosys.v"
	sed -E '/^\s*(input|output)\b/{n;/^\s*wire\b/d}' $@.yosys.v > $@
	rm -f $@.top.v $@.prims.v $@.yosys.v

# 5. SILVER annotations, generated from the ports. The buses are bit-major:
#    inaK[d-1:0] holds the d shares of bit K of a. With N bits per operand:
#      inaK -> variable K,  inbK -> N+K,  inaK_prev -> 2N+K,  outK -> K
#      clk -> clock,  rnd -> refresh
$(W)gadgets/%.silver.v: $(W)gadgets/%.flat.v
	@n=$$(grep -cE '^\s*input (\[[0-9]+:0\] )?ina[0-9]+;' $<)
	args=(-e 's/^(\s*input clk;)/(* SILVER="clock" *) \1/')
	args+=(-e 's/^(\s*input (\[[0-9]+:0\] )?rnd;)/(* SILVER="refresh" *) \1/')
	for ((k = 0; k < n; k++)); do
	  args+=(-e "s/^(\s*input \[([0-9]+):0\] ina$$k;)/(* SILVER=\"$${k}_[\2:0]\" *) \1/")
	  args+=(-e "s/^(\s*input \[([0-9]+):0\] inb$$k;)/(* SILVER=\"$$((n + k))_[\2:0]\" *) \1/")
	  args+=(-e "s/^(\s*input \[([0-9]+):0\] ina$${k}_prev;)/(* SILVER=\"$$((2 * n + k))_[\2:0]\" *) \1/")
	  args+=(-e "s/^(\s*output \[([0-9]+):0\] out$$k;)/(* SILVER=\"$${k}_[\2:0]\" *) \1/")
	done
	sed -E "$${args[@]}" $< > $@
	ports=$$(grep -cE '^\s*(input|output)\b' $<); got=$$(grep -c 'SILVER=' $@)
	[ "$$got" -eq "$$ports" ] || { echo "$*: $$got of $$ports ports annotated" >&2; exit 1; }

# 6. instance -> netlist hash. Instances whose annotated netlists are identical
#    (apart from the module name) get identical verdicts, so SILVER runs once per
#    distinct netlist:  HASH_<id> := <h>,  HASHES += <h>,  REP_<h> := <first id>
$(W)hashes.mk: $(IDS:%=$(W)gadgets/%.silver.v)
	@: > $@.tmp
	for id in $(IDS); do
	  h=$$(sed -E '0,/^module /s/^module [^(]+\(/module G(/' $(W)gadgets/$$id.silver.v | grep -v '^/\*' | md5sum | cut -c1-12)
	  echo "HASH_$$id := $$h" >> $@.tmp
	  grep -q "^REP_$$h " $@.tmp || printf 'HASHES += %s\nREP_%s := %s\n' $$h $$h $$id >> $@.tmp
	done
	mv $@.tmp $@
	echo "$$(grep -c '^HASHES' $@) distinct netlists among $(words $(IDS)) instances"

ifeq ($(filter clean distclean list convert matchi $(W)matchi/% equiv post/$(TOP).post.v post/equiv.log $(PRE_CONV) $(POST_CONV),$(MAKECMDGOALS)),)
ifneq ($(IDS),)
-include $(W)hashes.mk
endif
endif

# 7. SILVER, once per distinct netlist (cell library: the 'Yosys' cells in
#    SILVER's cell/Library.txt)
.SECONDEXPANSION:
silver_cache/%.log: $(W)gadgets/$$(REP_$$*).silver.v
	@mkdir -p silver_cache
	echo "SILVER netlist $* ($(REP_$*) and identical instances)"
	sed -E '0,/^module /s/^module [^(]+\(/module G(/' $< > silver_cache/$*.v
	LD_LIBRARY_PATH=$(SILVER)/lib $(SILVER)/bin/verify \
	  --verilog=1 --verilog-libfile=$(SILVER)/cell/Library.txt \
	  --verilog-libname=NANG45 --verilog-design_file=$(abspath silver_cache)/$*.v \
	  --verilog-module_name=G --insfile=$(abspath silver_cache)/$*.nl \
	  --cores=$(SILVER_CORES) --memory=$(SILVER_MEMORY) 2>&1 | sed 's/\x1b\[[0-9;]*m//g' > $@.tmp
	grep -q 'PINI.robust' $@.tmp || { cat $@.tmp >&2; echo "SILVER failed on netlist $*" >&2; exit 1; }
	mv $@.tmp $@

$(W)gadgets/%.silver.log: silver_cache/$$(HASH_$$*).log
	@{ echo "netlist $(HASH_$*)"; cat $<; } > $@

# 8. one line per instance; columns are the SILVER properties
summary: $(W)summary.txt
	@cat $<

$(W)summary.txt: $(LOGS)
	@props="probing.standard probing.robust NI.standard NI.robust SNI.standard SNI.robust PINI.standard PINI.robust uniformity"
	{ printf '%-22s %-12s' gadget netlist; for p in $$props; do printf ' %-16s' $$p; done; printf '  module\n'
	  for id in $(IDS); do
	    printf '%-22s %-12s' $$id "$$(sed -n '1s/^netlist //p' $(W)gadgets/$$id.silver.log)"
	    for p in $$props; do
	      r=$$(sed -n "s/.*\] $$p .*-- \([A-Z]*\)\..*/\1/p" $(W)gadgets/$$id.silver.log | head -n 1)
	      printf ' %-16s' "$${r:-?}"
	    done
	    printf '  %s\n' "$$(grep -m1 "^NAME_$$id " $(W)gadgets.mk | sed 's/^[^=]*= //; s/\$$\$$/$$/g')"
	  done; } > $@
	echo >> $@
	for p in $$props; do
	  printf '%-16s PASS %3d  FAIL %3d\n' $$p \
	    $$(grep -l "\] $$p .*-- PASS" $(LOGS) | wc -l) $$(grep -l "\] $$p .*-- FAIL" $(LOGS) | wc -l)
	done >> $@
	echo "$$(wc -w <<< '$(IDS)') instances, $$(sed -n '1s/^netlist //p' $(LOGS) | sort -u | wc -l) distinct netlists checked by SILVER" >> $@

# ---------------------------------------------------------------------------
# MATCHI
# ---------------------------------------------------------------------------
matchi_dir:
	mkdir -p $(W)matchi

.SECONDARY: $(CORE_NAMES:%=$(W)matchi/%.json)

# M1. the core (MSKaes_32bits_core inside the smaesh_hpc instance) with its
#     sub-hierarchy, annotated as in SMAesH's RTL. The share count comes from
#     the width of sh_data_in (128*d).
#     MATCHI reads attribute strings verbatim, so the "1 " Yosys writes for the
#     string "1" (to tell it apart from a bit constant) is turned back into "1".
$(W)matchi/%.json: $(CONV) | matchi_dir
	@path='$(CORE_$*)'; [ -n "$$path" ] || { echo "unknown core $* (CORES = $(CORES))" >&2; exit 1; }
	core='MSKaes_32bits_core$$$(TOP).'"$$path"'.aes_core'
	re=$$(printf '%s' "$$core" | sed 's/[][\.$$*^/]/\\&/g')
	w=$$(sed -n "/^module \\\\$$re (/,/^endmodule/{s/^ *input \[\([0-9]*\):0\] sh_data_in;/\1/p;/^endmodule/q}" $<)
	[ -n "$$w" ] || { echo "module $$core (with sh_data_in) not found in $<" >&2; exit 1; }
	d=$$(( (w + 1) / 128 ))
	cat > $@.ys <<'EOF'
	read_json $(CONV:.v=.json)
	hierarchy -purge_lib -top @CORE@
	setattr -mod -set matchi_prop "PINI" -set matchi_strat "composite_top" -set matchi_arch "loopy" -set matchi_shares @D@ MSKaes_32bits_core$$*
	setattr -set matchi_type "clock" MSKaes_32bits_core$$*/w:clk
	setattr -set matchi_type "control" MSKaes_32bits_core$$*/w:rst MSKaes_32bits_core$$*/w:busy MSKaes_32bits_core$$*/w:valid_in MSKaes_32bits_core$$*/w:in_ready MSKaes_32bits_core$$*/w:out_valid MSKaes_32bits_core$$*/w:out_ready MSKaes_32bits_core$$*/w:inverse MSKaes_32bits_core$$*/w:key_schedule_only MSKaes_32bits_core$$*/w:last_key_pre_valid MSKaes_32bits_core$$*/w:mode_256 MSKaes_32bits_core$$*/w:mode_192 MSKaes_32bits_core$$*/w:in_ready_rnd MSKaes_32bits_core$$*/w:rnd_bus0_valid_for_rfrsh
	setattr -set matchi_type "sharings_dense" -set matchi_active "valid_in" MSKaes_32bits_core$$*/w:sh_data_in MSKaes_32bits_core$$*/w:sh_key
	setattr -set matchi_type "sharings_dense" -set matchi_active "out_valid" MSKaes_32bits_core$$*/w:sh_data_out
	setattr -set matchi_type "sharings_dense" -set matchi_active "1" MSKaes_32bits_core$$*/w:sh_last_key_col
	setattr -set matchi_type "random" -set matchi_active "1" MSKaes_32bits_core$$*/w:rnd_bus*w
	setattr -mod -set matchi_prop "PINI" -set matchi_strat "assumed" -set matchi_arch "pipeline" -set matchi_shares @D@ MSKg4mul_hpc3$$* MSKg16mul_hpc3$$*
	setattr -set matchi_type "clock" MSKg4mul_hpc3$$*/w:clk MSKg16mul_hpc3$$*/w:clk
	setattr -set matchi_type "sharing" -set matchi_latency 0 MSKg4mul_hpc3$$*/w:ina? MSKg16mul_hpc3$$*/w:ina? MSKg4mul_hpc3$$*/w:inb? MSKg16mul_hpc3$$*/w:inb?
	setattr -set matchi_type "sharing" -set matchi_latency 1 MSKg4mul_hpc3$$*/w:ina?_prev MSKg16mul_hpc3$$*/w:ina?_prev MSKg4mul_hpc3$$*/w:out? MSKg16mul_hpc3$$*/w:out?
	setattr -set matchi_type "random" -set matchi_latency 0 MSKg4mul_hpc3$$*/w:rnd MSKg16mul_hpc3$$*/w:rnd
	write_json @OUT@
	EOF
	sed -i "s|@CORE@|$$core|; s|@D@|$$d|g; s|@OUT@|$@.tmp|" $@.ys
	$(YOSYS) -q -s $@.ys
	sed 's/"matchi_active": "1 "/"matchi_active": "1"/' $@.tmp > $@
	rm -f $@.tmp $@.ys
	echo $$d > $(W)matchi/$*.shares
	echo "$*: $$core, d=$$d, $$(grep -c '"matchi_strat": "assumed"' $@) gadgets assumed PINI"

# M2. simulation netlist: the converted netlist with each smaesh_hpc instance
#     renamed to its last name component
$(W)matchi/$(TOP).sim.v: $(CONV) Makefile | matchi_dir
	@sed $(foreach c,$(CORE_NAMES),-e 's/\\$(subst .,\.,$(CORE_$(c))) /$(c)/') $< > $@
	for c in $(CORE_NAMES); do
	  n=$$(grep -cE "^  \S+ +$$c \($$" $@ || true)
	  [ "$$n" -eq 1 ] || { echo "instance $$c: found $$n times in $@" >&2; exit 1; }
	done

# M3. gate models for the converted netlist, and a second simulation root that
#     dumps the cores' ports from the end of the pad reset on
$(W)matchi/sim_support.v: Makefile | matchi_dir
	@printf '%s\n' \
	  'module BUF (input A, output Y); assign Y = A; endmodule' \
	  'module NOT (input A, output Y); assign Y = ~A; endmodule' \
	  'module AND (input A, input B, output Y); assign Y = A & B; endmodule' \
	  'module OR  (input A, input B, output Y); assign Y = A | B; endmodule' \
	  'module XOR (input A, input B, output Y); assign Y = A ^ B; endmodule' \
	  'module MUX (input A, input B, input S, output Y); assign Y = S ? B : A; endmodule' \
	  'module DFF (input C, input D, output Q); reg q; always @(posedge C) q <= D; assign Q = q; endmodule' \
	  'module matchi_dump;' \
	  '  reg [8*1024-1:0] vcd;' \
	  '  initial begin' \
	  '    if (!$$value$$plusargs("matchi_vcd=%s", vcd)) $$fatal(1, "no +matchi_vcd");' \
	  '    @(posedge $(TB_RESET));' \
	  '    $$dumpfile(vcd);' \
	  $(foreach c,$(CORE_NAMES),'    $$dumpvars(1, $(TB_CHIP).$(c).aes_core);') \
	  '  end' \
	  'endmodule' > $@

# M4. the simulation (matchi_tb.py also merges the scopes icarus repeats per
#     dumped core: MATCHI only looks in the first scope of a name)
$(W)matchi/cores.vcd: $(W)matchi/$(TOP).sim.v $(W)matchi/sim_support.v $(MATCHI_TB)
	@for f in $(SCL_MODELS) $(IO_MODELS) $(PROJECT)/cocotb/chip_top_tb.py $(PROJECT)/cocotb/chip_top_wrapper.v $(PROJECT)/src/slot_defines.svh; do
	  [ -f "$$f" ] || { echo "not found: $$f (set PROJECT, PDK_ROOT/PDK or SCL_MODELS/IO_MODELS)" >&2; exit 1; }
	done
	[ -n "$(IP_MODELS)" ] || { echo "no ws_ip models under $(PROJECT)/ip (set PROJECT or IP_MODELS)" >&2; exit 1; }
	echo "simulating $(TOP) (one AES-128 block per core, ~6 min) ..."
	PYTHONPATH="$(abspath $(PROJECT)/cocotb):$(abspath $(dir $(MATCHI_TB)))$${PYTHONPATH:+:$$PYTHONPATH}" \
	MATCHI_SOURCES="$(abspath $(W)matchi/$(TOP).sim.v $(W)matchi/sim_support.v $(SCL_MODELS) $(IO_MODELS) $(IP_MODELS))" \
	MATCHI_INCLUDES="$(abspath $(PROJECT)/src)" SLOT=$(SLOT) \
	MATCHI_BUILD=$(abspath $(W)matchi/sim) MATCHI_VCD=$(abspath $@).raw \
	  $(PYTHON) $(MATCHI_TB) > $(W)matchi/sim.log 2>&1 || {
	    echo "simulation failed, full log in $(W)matchi/sim.log; compiler/simulator messages:" >&2
	    grep -iE 'error|cannot|unable|not found|no such|unknown module|syntax|FAIL' $(W)matchi/sim.log \
	      | grep -v '^\s*File \|Traceback\|CalledProcessError\|raise ' | head -n 40 >&2
	    exit 1; }
	[ -s $@.raw ] || { echo "simulation wrote no VCD ($@.raw), see $(W)matchi/sim.log" >&2; exit 1; }
	mv $@.raw $@

# M5. MATCHI. The log is kept whatever the verdict; see `make matchi`.
$(W)matchi/%.log: $(W)matchi/%.json $(W)matchi/cores.vcd
	@echo "MATCHI on $* ..."
	$(MATCHI) --json $< --vcd $(W)matchi/cores.vcd --dut $(TB_CHIP).$*.aes_core \
	  --gname 'MSKaes_32bits_core$$$(TOP).$(CORE_$*).aes_core' $(MATCHI_FLAGS) > $@.tmp 2>&1 || true
	mv $@.tmp $@

matchi: $(CORE_NAMES:%=$(W)matchi/%.log)
	@for c in $(CORE_NAMES); do
	  l=$(W)matchi/$$c.log; cyc=$$(grep -o 'Simu cycle [0-9]*/[0-9]*' $$l | tail -n 1 | cut -d' ' -f3 || true)
	  if grep -q '^Verification successful' $$l; then r=PASS; why=""
	  else r=FAIL; why=$$(grep -m1 '^Error' $$l || tail -n 1 $$l); fi
	  printf '%-12s d=%s  %-4s  cycles %-9s %s\n' $$c "$$(cat $(W)matchi/$$c.shares)" $$r "$${cyc:-?}" "$$why"
	done

# clean: the current stage's work files; distclean: both stages, both
# conversions and the SILVER cache
clean:
	rm -rf $(W)gadgets $(W)gadgets.mk $(W)hashes.mk $(W)summary.txt $(W)matchi

distclean:
	rm -rf pre post silver_cache $(PRE_CONV) $(PRE_CONV:.v=.json)

# ---------------------------------------------------------------------------
# Quick run: SILVER on one 2-share MSKg4mul_hpc3 instance, then MATCHI on both
# cores. QUICK_GADGET must be an instance in the d=2 core (00..11; see
# $(STAGE)/gadgets.mk), the d=3 ones take hours in SILVER.
# ---------------------------------------------------------------------------
QUICK_GADGET ?= MSKg4mul_hpc3_00

.PHONY: quick
quick: $(W)gadgets/$(QUICK_GADGET).silver.log matchi
	@echo "SILVER $(QUICK_GADGET):"
	sed 's/\x1b\[[0-9;]*m//g' $< | grep -E '\] (probing|NI|SNI|PINI)' | sed 's/^\[ *[0-9.]*\] /  /'
