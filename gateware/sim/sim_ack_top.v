// Simulation top for the bus ack contract: base_regs and every single-cycle slave, plus bus_cdc with a
// pwm_timer on sclk behind it (a slave that answers several clocks late), all on the same bus_stb with no
// masking. cocotb drives the bus directly (no bridge). A slave must ack only the strobes that hit it.
// i2c_master sits on an odd word (0x3004) to check its register decode. These must equal test_bus_ack.py.
module sim_ack_top (
    input         clk,
    input         rst,
    input         sclk,
    input  [29:0] bus_adr,
    input  [31:0] bus_dat_w,
    input         bus_we,
    input         bus_stb,
    output [31:0] bus_dat_r,
    output        bus_ack
);
    wire [31:0] i2c_dat, dvp_dat, mtr_dat, cdc_dat, pwm_dat, spi_dat, pat_dat, fb_dat, st_dat, dt_dat, cap_dat,
                ring_dat;
    wire        i2c_ack, dvp_ack, mtr_ack, cdc_ack, pwm_ack, spi_ack, pat_ack, fb_ack, st_ack, dt_ack, cap_ack,
                ring_ack;
    wire        i2c_hit, dvp_hit, mtr_hit, cdc_hit, pwm_hit, spi_hit, pat_hit, fb_hit, st_hit, dt_hit, cap_hit,
                ring_hit;
    wire        led;

    base_regs #(.LED_WIDTH(1), .BTN_WIDTH(2)) regs (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(bus_dat_r), .bus_ack(bus_ack), .leds(led), .buttons(2'b00),
        .ext_hit(i2c_hit | dvp_hit | mtr_hit | cdc_hit | pwm_hit | spi_hit | pat_hit | fb_hit | st_hit | dt_hit
                 | cap_hit | ring_hit),
        .ext_dat_r(i2c_dat | dvp_dat | mtr_dat | cdc_dat | pwm_dat | spi_dat | pat_dat | fb_dat | st_dat | dt_dat
                   | cap_dat | ring_dat),
        .ext_ack(i2c_ack | dvp_ack | mtr_ack | cdc_ack | pwm_ack | spi_ack | pat_ack | fb_ack | st_ack | dt_ack
                 | cap_ack | ring_ack));

    i2c_master #(.BASE(32'h0000_3004), .DIV(50)) i2c (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(i2c_dat), .bus_ack(i2c_ack), .hit(i2c_hit),
        .scl_low(), .sda_low(), .scl_in(1'b1), .sda_in(1'b1));
    dvp_frontend #(.BASE(32'h0000_4000)) dvp (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(dvp_dat), .bus_ack(dvp_ack), .hit(dvp_hit), .xclk(),
        .pclk(1'b0), .vsync(1'b0), .href(1'b0), .d(8'd0), .wstart(), .wvalid(), .wdata(), .wend());
    // W = 32: the count fills the whole word
    clk_meter #(.BASE(32'h0000_5000), .N(1), .GATE(100), .W(32)) mtr (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(mtr_dat), .bus_ack(mtr_ack), .hit(mtr_hit), .mclk(sclk), .lock(1'b1));

    wire [29:0] s_adr;
    wire [31:0] s_dat_w, s_dat_r;
    wire        s_we, s_stb, s_ack, s_hit;
    bus_cdc #(.BASE(32'h0000_6000), .WORDS(5)) cdc (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(cdc_dat), .bus_ack(cdc_ack), .hit(cdc_hit),
        .sclk(sclk), .srst(rst), .s_adr(s_adr), .s_dat_w(s_dat_w), .s_we(s_we), .s_stb(s_stb),
        .s_dat_r(s_dat_r), .s_ack(s_ack));
    pwm_timer #(.BASE(32'h0000_6000)) slow (
        .clk(sclk), .rst(rst), .bus_adr(s_adr), .bus_dat_w(s_dat_w), .bus_we(s_we), .bus_stb(s_stb),
        .bus_dat_r(s_dat_r), .bus_ack(s_ack), .hit(s_hit), .pwm());

    pwm_timer #(.BASE(32'h0000_7000)) pwm (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(pwm_dat), .bus_ack(pwm_ack), .hit(pwm_hit), .pwm());
    spi_master #(.BASE(32'h0000_8000)) spi (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(spi_dat), .bus_ack(spi_ack), .hit(spi_hit), .sck(), .cs_n(), .mosi(), .miso(1'b0));
    hdmi_testpat #(.BASE(32'h0000_9000)) pat (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(pat_dat), .bus_ack(pat_ack), .hit(pat_hit),
        .pclk(1'b0), .prst(1'b1), .tmds0(), .tmds1(), .tmds2());
    cam_fb #(.BASE(32'h0000_A000), .W(16), .H(2), .STRIDE(64)) fb (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(fb_dat), .bus_ack(fb_ack), .hit(fb_hit),
        .wclk(1'b0), .wstart(1'b0), .wvalid(1'b0), .wdata(8'd0), .wend(1'b0),
        .cmd_valid(), .cmd_ready(1'b0), .cmd_write(), .cmd_addr(), .cmd_len(), .wd_ready(1'b0), .wd_data(),
        .rd_valid(1'b0), .rd_data(16'd0), .done(1'b0), .req_t(1'b0), .req_line(8'd0), .frame_t(1'b0),
        .lb_we(), .lb_addr(), .lb_data(), .have_frame());
    sdram_test #(.BASE(32'h0000_B000)) st (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(st_dat), .bus_ack(st_ack), .hit(st_hit), .rd_lat(),
        .m_valid(), .m_ready(1'b0), .m_write(), .m_addr(), .m_wdata(), .m_wmask(),
        .m_rd_valid(1'b0), .m_rd_data(32'd0));
    ddr3_test #(.BASE(32'h0000_C000)) dt (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(dt_dat), .bus_ack(dt_ack), .hit(dt_hit),
        .init_done(1'b0), .calib_done(1'b0), .calib_fail(1'b0), .rd_delay(24'd0),
        .m_valid(), .m_ready(1'b0), .m_write(), .m_addr(), .m_wdata(), .m_wmask(),
        .m_rd_valid(1'b0), .m_rd_data(256'd0));
    capture #(.BASE(32'h0001_0000), .DEPTH(16)) cap (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(cap_dat), .bus_ack(cap_ack), .hit(cap_hit),
        .wclk(1'b0), .wstart(1'b0), .wvalid(1'b0), .wdata(8'd0), .wend(1'b0));
    frame_ring #(.BASE(32'h0002_0000), .SLOT_WORDS(256), .NSLOTS(4), .SEQW(4), .FIFO_AW(4)) ring (
        .clk(clk), .rst(rst), .bus_adr(bus_adr), .bus_dat_w(bus_dat_w), .bus_we(bus_we), .bus_stb(bus_stb),
        .bus_dat_r(ring_dat), .bus_ack(ring_ack), .hit(ring_hit),
        .wclk(1'b0), .wstart(1'b0), .wvalid(1'b0), .wdata(8'd0), .wend(1'b0),
        .cmd_valid(), .cmd_ready(1'b0), .cmd_write(), .cmd_addr(), .cmd_len(), .wd_ready(1'b0), .wd_data(),
        .rd_valid(1'b0), .rd_data(16'd0), .done(1'b0));
endmodule
