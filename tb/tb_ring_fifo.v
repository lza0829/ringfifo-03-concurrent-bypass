`timescale 1ns/1ps

// 同拍读写对拍测试台（03-concurrent-bypass）
//
// SEG 选择跑哪一段；后端在“三段（空/半满/满）每段结束后立刻综合”。
//   SEG=0 空态同拍    : 空且同拍写读 → 读口拿到本拍写入值，水位仍零
//   SEG=1 半满同拍    : 非空同拍写读 → 水位守恒，读口为旧队头，数据序不乱
//   SEG=2 满态同拍    : 满同拍写读 → 仍满，新尾入队、旧头出队
//   SEG=3 邻档隔离    : 浅环空态结论落盘后切中环十写入队，浅环结论不被冲掉
//   SEG=4 深环序列    : 深环二十写入队 / 出八回落（队册深环演阵）
//   SEG=5 五写入队    : 浅环五写入队（水位 5）再出两笔（水位 3），核数据序
//   SEG=9 负例遮蔽    : 关掉同拍写使能（MASK_WR）掩盖空态问题；水位看着正常，
//                       读数据却仍是陈旧值 → 必须判红
//
// 每拍都打印 ROW 行（读数据、水位、满空都带出），供入队席 / 出队席 / 波迹屏 /
// 导出摘要同轮对拍。SUMMARY 行供后端核段别、轮数、末态与红绿态。
module tb_ring_fifo;
    parameter integer SEG = 0;
    parameter integer ROUNDS = 4;
    parameter integer SEL = 0;
    // 负例/红态用：BYPASS=0 复现旧行为，MASK_WR=1 关掉同拍写使能
    parameter BYPASS = 1;
    parameter MASK_WR = 0;

    reg clk = 0;
    reg rst_n = 0;
    reg [1:0] depth_sel = 0;
    reg wr_en = 0;
    reg [7:0] wr_data = 0;
    reg rd_en = 0;
    wire full, almost_full, empty, almost_empty;
    wire [7:0] rd_data;
    wire [5:0] level;

    always #5 clk = ~clk;

    ring_fifo_top #(.BYPASS(BYPASS), .MASK_WR(MASK_WR)) dut (
        .clk(clk), .rst_n(rst_n), .depth_sel(depth_sel),
        .wr_en(wr_en), .wr_data(wr_data), .full(full), .almost_full(almost_full),
        .rd_en(rd_en), .rd_data(rd_data), .empty(empty), .almost_empty(almost_empty),
        .level(level)
    );

    integer cycle;
    integer fail;
    integer level_fail;
    integer data_fail;
    integer i;
    integer round;
    integer base;
    integer wr_base;
    integer rd_base;

    reg [8*40-1:0] seg_name;

    task tick;
        begin
            @(posedge clk);
            #1;
            cycle = cycle + 1;
            $display("ROW %0d sel=%0d wr=%0d wd=%02h rd=%0d rdv=%02h full=%0d empty=%0d af=%0d ae=%0d lvl=%0d seg=%0d",
                cycle, depth_sel, wr_en, wr_data, rd_en, rd_data, full, empty,
                almost_full, almost_empty, level, SEG);
        end
    endtask

    task reset_dut;
        begin
            rst_n = 0; tick;
            rst_n = 1; tick;
            $display("RST @%0d seg=%0d", cycle, SEG);
        end
    endtask

    // kind: 0=水位/标志核，1=读数据核；负例里两者分开记账，
    // 以便后端证明「水位看着正常、读数据已陈旧」的遮蔽现象。
    task check(input integer kind, input integer cond, input [8*56-1:0] what);
        begin
            if (!cond) begin
                if (kind == 1) begin
                    $display("FAIL data %0s @%0d", what, cycle);
                    data_fail = data_fail + 1;
                end else begin
                    $display("FAIL level %0s @%0d", what, cycle);
                    level_fail = level_fail + 1;
                end
                fail = fail + 1;
            end
        end
    endtask

    task seg_empty_concurrent;
        begin
            seg_name = "empty_concurrent";
            for (round = 0; round < ROUNDS; round = round + 1) begin
                reset_dut;
                base = cycle;
                for (i = 0; i < 2; i = i + 1) begin
                    wr_en = 1; rd_en = 1;
                    wr_data = 8'hE0 + (round * 8) + i;
                    tick;
                    check(1, rd_data === wr_data, "empty-concurrent read must equal beat write");
                    check(0, level === 0, "empty-concurrent level must stay 0");
                    check(0, empty === 1'b1, "empty-concurrent must stay empty");
                    check(0, full === 1'b0, "empty-concurrent must not report full");
                end
                wr_en = 0; rd_en = 0; tick;
                check(0, level === 0 && empty === 1'b1, "empty-concurrent settle must keep empty");
            end
            $display("SEG %0s ROUNDS %0d BASE %0d END %0d", seg_name, ROUNDS, base, cycle);
        end
    endtask

    // 半满：先灌 5 笔（水位 5），同拍写读 5 拍（水位恒 5、读旧队头），
    // 再出 2 笔（水位 3），最后出完剩余 3 笔（空）。数据序须严格 FIFO。
    task seg_half_concurrent;
        begin
            seg_name = "half_concurrent";
            for (round = 0; round < ROUNDS; round = round + 1) begin
                reset_dut;
                wr_base = 8'h20 + (round * 8'h20);
                for (i = 0; i < 5; i = i + 1) begin
                    wr_en = 1; rd_en = 0; wr_data = wr_base + i; tick;
                end
                wr_en = 0; tick;
                check(0, level === 5 && empty === 1'b0 && full === 1'b0, "half prefill must be 5/8");
                base = cycle;
                for (i = 0; i < 5; i = i + 1) begin
                    wr_en = 1; rd_en = 1;
                    wr_data = 8'hA0 + (round * 8'h10) + i;
                    tick;
                    check(1, rd_data === (wr_base + i), "half-concurrent read must be old head");
                    check(1, rd_data !== wr_data, "half-concurrent read must not bypass new tail");
                    check(0, level === 5, "half-concurrent level must conserve at 5");
                    check(0, empty === 1'b0, "half-concurrent must stay non-empty");
                end
                wr_en = 0; rd_en = 0; tick;
                check(0, level === 5, "half-concurrent settle level must stay 5");
                // 出 2 笔 -> 水位 3（半出回落）
                for (i = 0; i < 2; i = i + 1) begin
                    rd_en = 1; wr_en = 0; tick;
                end
                rd_en = 0; tick;
                check(0, level === 3, "half drain must fall to 3");
                // 出完剩余 3 笔：新尾顺序不得拧花
                for (i = 2; i < 5; i = i + 1) begin
                    rd_en = 1; wr_en = 0; tick;
                    check(1, rd_data === (8'hA0 + (round * 8'h10) + i), "half drain order must follow FIFO");
                end
                rd_en = 0; tick;
                check(0, level === 0 && empty === 1'b1, "half drain must end empty");
            end
            $display("SEG %0s ROUNDS %0d BASE %0d END %0d", seg_name, ROUNDS, base, cycle);
        end
    endtask

    // 满态：灌满 8 格；先做「满写不读」探针（水位不动）；再同拍写读 4 拍
    // （仍满、读旧头、新尾真入队）；最后排空核新旧顺序。
    task seg_full_concurrent;
        begin
            seg_name = "full_concurrent";
            for (round = 0; round < ROUNDS; round = round + 1) begin
                reset_dut;
                wr_base = 8'h10 + (round * 8'h20);
                for (i = 0; i < 8; i = i + 1) begin
                    wr_en = 1; rd_en = 0; wr_data = wr_base + i; tick;
                end
                wr_en = 0; tick;
                check(0, level === 8 && full === 1'b1, "full prefill must be 8/8");
                // 满写不读：不得涨水位，不得覆盖队头
                wr_en = 1; rd_en = 0; wr_data = 8'hDE; tick;
                wr_en = 0; tick;
                check(0, level === 8 && full === 1'b1, "full write without read must stay full");
                base = cycle;
                for (i = 0; i < 4; i = i + 1) begin
                    wr_en = 1; rd_en = 1;
                    wr_data = 8'h90 + (round * 8'h20) + i;
                    tick;
                    check(1, rd_data === (wr_base + i), "full-concurrent read must be old head");
                    check(0, level === 8, "full-concurrent level must stay 8");
                    check(0, full === 1'b1, "full-concurrent must stay full");
                end
                wr_en = 0; rd_en = 0; tick;
                check(0, level === 8 && full === 1'b1, "full-concurrent settle must stay full");
                for (i = 4; i < 8; i = i + 1) begin
                    rd_en = 1; wr_en = 0; tick;
                    check(1, rd_data === (wr_base + i), "full drain old head order");
                end
                for (i = 0; i < 4; i = i + 1) begin
                    rd_en = 1; wr_en = 0; tick;
                    check(1, rd_data === (8'h90 + (round * 8'h20) + i), "full drain new tail order");
                end
                rd_en = 0; tick;
                check(0, level === 0 && empty === 1'b1, "full drain must end empty");
            end
            $display("SEG %0s ROUNDS %0d BASE %0d END %0d", seg_name, ROUNDS, base, cycle);
        end
    endtask

    // 邻档隔离：浅环空态同拍结论先落盘，切中环十写入队，再回浅环复验；
    // 浅环自己的空结论与旁路结论不得被中环段冲掉。
    task seg_neighbor_isolation;
        begin
            seg_name = "neighbor_isolation";
            rst_n = 0; tick; rst_n = 1; depth_sel = 2'd0; tick;
            for (i = 0; i < 2; i = i + 1) begin
                wr_en = 1; rd_en = 1; wr_data = 8'hE8 + i; tick;
                check(1, rd_data === wr_data, "iso shallow empty-concurrent bypass");
                check(0, level === 0 && empty === 1'b1, "iso shallow empty-concurrent level");
            end
            wr_en = 0; rd_en = 0; tick;
            base = cycle;
            rst_n = 0; tick; rst_n = 1; depth_sel = 2'd1; tick;
            for (i = 0; i < 10; i = i + 1) begin
                wr_en = 1; rd_en = 0; wr_data = 8'h30 + i; tick;
            end
            wr_en = 0; tick;
            check(0, level === 10 && depth_sel === 2'd1, "iso mid level must be 10");
            check(0, empty === 1'b0, "iso mid must be non-empty");
            rst_n = 0; tick; rst_n = 1; depth_sel = 2'd0; tick;
            check(0, level === 0 && empty === 1'b1, "iso back-to-shallow must be empty");
            wr_en = 1; rd_en = 1; wr_data = 8'hEA; tick;
            check(1, rd_data === wr_data, "iso back-to-shallow bypass still works");
            check(0, level === 0, "iso back-to-shallow level zero");
            wr_en = 0; rd_en = 0; tick;
            $display("SEG %0s ROUNDS 1 BASE %0d END %0d", seg_name, base, cycle);
        end
    endtask

    // 深环序列：二十写入队（水位 20），出八回落（水位 12）。
    task seg_deep;
        begin
            seg_name = "deep_sequence";
            rst_n = 0; tick; rst_n = 1; depth_sel = 2'd2; tick;
            base = cycle;
            for (i = 0; i < 20; i = i + 1) begin
                wr_en = 1; rd_en = 0; wr_data = 8'h40 + i; tick;
            end
            wr_en = 0; tick;
            check(0, level === 20 && depth_sel === 2'd2, "deep level must be 20");
            for (i = 0; i < 8; i = i + 1) begin
                rd_en = 1; wr_en = 0; tick;
                check(1, rd_data === (8'h40 + i), "deep read order");
            end
            rd_en = 0; tick;
            check(0, level === 12, "deep drain must fall to 12");
            $display("SEG %0s ROUNDS 1 BASE %0d END %0d", seg_name, base, cycle);
        end
    endtask

    // 浅环五写入队（水位 5），同拍不参与；再出两笔落到水位 3。
    // 这段给入队席/出队席手工记账对拍：写拍涨一、读拍落一。
    task seg_five_ten;
        begin
            seg_name = "five_write";
            rst_n = 0; tick; rst_n = 1; depth_sel = 2'd0; tick;
            base = cycle;
            for (i = 0; i < 5; i = i + 1) begin
                wr_en = 1; rd_en = 0; wr_data = 8'h10 + i; tick;
                check(0, level === (i + 1), "five-write level must climb by 1");
            end
            wr_en = 0; tick;
            check(0, level === 5, "five-write level must be 5");
            for (i = 0; i < 2; i = i + 1) begin
                rd_en = 1; wr_en = 0; tick;
            end
            rd_en = 0; tick;
            check(0, level === 3, "five-write drain must fall to 3");
            // 出剩余三笔核数据序
            for (i = 2; i < 5; i = i + 1) begin
                rd_en = 1; wr_en = 0; tick;
                check(1, rd_data === (8'h10 + i), "five-write drain order");
            end
            rd_en = 0; tick;
            check(0, level === 0 && empty === 1'b1, "five-write drain must end empty");
            $display("SEG %0s ROUNDS 1 BASE %0d END %0d", seg_name, base, cycle);
        end
    endtask

    // 负例：MASK_WR=1 关掉空态同拍写使能。水位/空看似正常（零/空），
    // 读数据却拿不到本拍写入值 —— 数据核必须判红，证明遮蔽不可取。
    task seg_negative;        begin
            seg_name = "negative_mask_wr";
            reset_dut;
            base = cycle;
            for (i = 0; i < 4; i = i + 1) begin
                wr_en = 1; rd_en = 1; wr_data = 8'hF0 + i; tick;
                // 水位核：遮蔽后看起来仍空（这正是负例的假象）
                check(0, level === 0 && empty === 1'b1, "negative masked level looks empty");
                // 数据核：读口吃陈旧值 → 红
                check(1, rd_data === (8'hF0 + i), "negative read must expose masked write");
            end
            wr_en = 0; rd_en = 0; tick;
            $display("SEG %0s ROUNDS 4 BASE %0d END %0d", seg_name, base, cycle);
        end
    endtask

    initial begin
        cycle = 0;
        fail = 0;
        level_fail = 0;
        data_fail = 0;
        $display("BEGIN ringfifo tb SEG=%0d ROUNDS=%0d SEL=%0d BYPASS=%0d MASK_WR=%0d",
                 SEG, ROUNDS, SEL, BYPASS, MASK_WR);
        rst_n = 0;
        wr_en = 0; rd_en = 0; wr_data = 0;
        depth_sel = SEL[1:0];
        repeat (2) tick;
        rst_n = 1;
        tick;

        case (SEG)
            0: seg_empty_concurrent;
            1: seg_half_concurrent;
            2: seg_full_concurrent;
            3: seg_neighbor_isolation;
            4: seg_deep;
            5: seg_five_ten;
            9: seg_negative;
            default: begin
                $display("FAIL level bad SEG=%0d", SEG);
                level_fail = level_fail + 1;
                fail = fail + 1;
            end
        endcase

        $display("SUMMARY seg=%0d fail=%0d level_fail=%0d data_fail=%0d cycle=%0d level=%0d full=%0d empty=%0d last_rd=%02h",
                 SEG, fail, level_fail, data_fail, cycle, level, full, empty, rd_data);
        if (fail == 0) $display("PASS all");
        else $display("FAIL count=%0d", fail);
        $display("END ringfifo tb");
        $finish;
    end
endmodule
