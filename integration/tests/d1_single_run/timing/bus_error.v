/* SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
 * SPDX-License-Identifier: MIT
 */
// The error slave of smart_run answers OKAY. Make it answer SLVERR on
// both response channels, and print what the trap CSRs hold.
`timescale 1ns/100ps
`define E tb.x_soc.x_axi_err
`define P tb.x_soc.x_cpu_sub_system_axi.x_c906_wrapper.x_cpu_top
`define T `P.x_aq_top_0.x_aq_core.x_aq_cp0_top.x_aq_cp0_regs.x_aq_cp0_trap_csr
module bus_error;
  reg [63:0] scratch = 64'b0;
  initial begin
    force `E.rresp_s1 = 2'b10;
    force `E.bresp_s1 = 2'b10;
  end
  always @(posedge `P.pll_core_cpuclk) begin
    scratch <= `T.mscratch;
    if (`P.pad_cpu_rst_b && scratch !== `T.mscratch)
      $display("LOG %h", `T.mscratch);
  end
endmodule
