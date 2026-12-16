/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
 * SPDX-License-Identifier: MIT
 */
// Passive top-level monitor for the unchanged T-Head smart_run platform.
`timescale 1ns/100ps
`define C tb.x_soc.x_cpu_sub_system_axi.x_c906_wrapper.x_cpu_top.x_aq_top_0.x_aq_core
`define P tb.x_soc.x_cpu_sub_system_axi.x_c906_wrapper.x_cpu_top
`define L `C.x_aq_lsu_top
module observe;
  integer n = 0;
  always @(posedge `P.pll_core_cpuclk) begin
    n <= n + 1;
    if (`P.pad_cpu_rst_b && n > 20)
      $display("EDGE %0d %b %h %b %h %b %b %b %b %b %b %b %b %h %b %h %b %h %b %h %b %h %b %h %b %b %h %b %b %h",
        n,`P.core0_pad_retire,`P.core0_pad_retire_pc,`C.idu_iu_ex1_inst_vld,`C.iu_rtu_ex1_cur_pc,
        `C.idu_iu_ex1_alu_sel,`C.idu_lsu_ex1_sel,`C.idu_iu_ex1_mult_sel,`C.idu_iu_ex1_bju_sel,
        `C.iu_ifu_bht_mispred,`C.iu_ifu_bht_taken,`C.iu_ifu_tar_pc_vld,`C.iu_ifu_br_vld,`C.iu_ifu_tar_pc,
        `C.lsu_rtu_ex2_data_vld,`C.lsu_rtu_ex2_dest_reg,
        `C.rtu_idu_fwd0_vld,`C.rtu_idu_fwd0_reg,`C.rtu_idu_fwd1_vld,`C.rtu_idu_fwd1_reg,`C.rtu_idu_fwd2_vld,`C.rtu_idu_fwd2_reg,
        `C.ifu_idu_id_inst_vld,`C.ifu_idu_id_inst,`C.idu_ifu_id_stall,`C.x_aq_ifu_top.icache_pcgen_grant,
        `C.x_aq_ifu_top.pcgen_icache_va,`C.x_aq_idu_top.x_aq_idu_id_ctrl.ctrl_dis_dep_stall,
        `C.ifu_iu_chgflw_vld,`C.iu_ifu_bht_cur_pc);
    if (`P.pad_cpu_rst_b && n > 20)
      $display("MEM %0d %h %h %h", n, `L.dc_pfb_ld_vld,
        `L.dc_pfb_ld_pc, `L.dc_pfb_ld_chk_pa);
    if (n > 30000) $fatal(1,"Probe timeout");
  end
endmodule
