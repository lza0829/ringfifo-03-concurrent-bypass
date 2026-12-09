// 同步环形 FIFO：写口入队 / 读口出队 / 满空与水位
//
// 同拍读写（03-concurrent-bypass）正确性钉死：
//   1) 空态同拍读写：读口必须旁路拿到「本拍写入值」，水位保持零；
//      不得出现「读口吃陈旧零、水位却非空」的旧行为。
//   2) 非空（含半满）同拍读写：水位守恒，读口必须给出「旧队头」，
//      不得把本拍新尾数据当成队头（数据序在波迹里不得拧花）。
//   3) 满态同拍读写：水位仍满；新尾入队、旧头出队。
//   4) 空态仅读（wr_en=0）：读口不得下水，rd_data 保持，水位保持零。
//
// 两个仅供负例/自检的参数（默认不改变正常行为）：
//   BYPASS = 0 复现旧行为：空态同拍读口吃陈旧零（红态导出用）。
//   MASK_WR = 1 复现「关掉同拍写使能掩盖空态问题」：空态同拍不写、
//     不读，水位看似为零，但读口仍是陈旧零；只有核读数据才能抓到。
module ring_fifo #(
    parameter DEPTH = 8,
    parameter WIDTH = 8,
    parameter ALMOST_FULL = 6,
    parameter ALMOST_EMPTY = 2,
    parameter BYPASS = 1,
    parameter MASK_WR = 0
) (
    input  wire             clk,
    input  wire             rst_n,
    input  wire             wr_en,
    input  wire [WIDTH-1:0] wr_data,
    output wire             full,
    output wire             almost_full,
    input  wire             rd_en,
    output reg  [WIDTH-1:0] rd_data,
    output wire             empty,
    output wire             almost_empty,
    output wire [$clog2(DEPTH+1)-1:0] level
);
    localparam PTR_W = $clog2(DEPTH);

    reg [WIDTH-1:0] mem [0:DEPTH-1];
    reg [PTR_W:0] wr_ptr;
    reg [PTR_W:0] rd_ptr;

    wire [PTR_W:0] wr_ptr_next = wr_ptr + {{PTR_W{1'b0}}, 1'b1};
    wire [PTR_W:0] rd_ptr_next = rd_ptr + {{PTR_W{1'b0}}, 1'b1};

    // 负例遮蔽：空态同拍读写整拍压掉——水位仍零、空标志仍亮，
    // 看起来「一切正常」，但读口只能吃陈旧值；只有核对读数据才会露馅。
    wire mask_beat = MASK_WR && rd_en && wr_en && empty;
    // 正常旁路只在 BYPASS=1 且未被负例遮蔽时生效。
    wire bypass_eff = BYPASS && !MASK_WR;

    // 空态同拍读写时读口也须动作（旁路），其余与旧规则一致。
    wire do_rd = rd_en && !mask_beat && (!empty || (bypass_eff && wr_en));
    // 满态同拍读写时，读出腾位后写口仍可入队；被负例遮蔽时整拍不动。
    wire do_wr = wr_en && !mask_beat && (!full || rd_en);
    // 仅「空态 + 同拍写读」需要旁路；非空（含满态）读口取旧队头。
    wire rd_bypass = do_rd && bypass_eff && wr_en && empty;

    assign level = wr_ptr - rd_ptr;
    assign empty = (level == 0);
    assign full  = (level == DEPTH);
    assign almost_full  = (level >= ALMOST_FULL);
    assign almost_empty = (level <= ALMOST_EMPTY);

    integer i;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            wr_ptr <= 0;
            rd_ptr <= 0;
            rd_data <= 0;
            for (i = 0; i < DEPTH; i = i + 1)
                mem[i] <= 0;
        end else begin
            if (do_wr) begin
                mem[wr_ptr[PTR_W-1:0]] <= wr_data;
                wr_ptr <= wr_ptr_next;
            end
            if (do_rd) begin
                // 空态同拍读写走旁路：mem 本拍尚未落盘，直接取 wr_data；
                // 非空（含满态）同拍取旧队头。
                rd_data <= rd_bypass ? wr_data : mem[rd_ptr[PTR_W-1:0]];
                rd_ptr <= rd_ptr_next;
            end
        end
    end
endmodule
