using System.Collections.ObjectModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media.Media3D;
using System.Windows.Threading;
using Microsoft.Win32;
using Palletizing.Core;
using Palletizing.Testing;

namespace Palletizing.Viewer;

public partial class MainWindow : Window
{
    private OrderPlanRequest currentOrder = NewOrder();
    private PlannerOptions plannerOptions = new();
    private CancellationTokenSource? cancellation;
    private OrderPlanResult? currentResult;
    private readonly ObservableCollection<PlanChoice> planChoices = new();
    private readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromMilliseconds(450) };
    private readonly DispatcherTimer calculationTimer = new() { Interval = TimeSpan.FromMilliseconds(100) };
    private readonly Stopwatch calculationWatch = new();
    private readonly PerspectiveCamera camera = new() { FieldOfView = 45 };
    private Point lastMouse;
    private MouseButton? dragButton;
    private double yaw = -45;
    private double pitch = 28;
    private double distance = 2600;
    private Point3D cameraTarget = new(550, 450, 550);

    public MainWindow()
    {
        InitializeComponent();
        Viewport.Camera = camera;
        timer.Tick += (_, _) => Step(1);
        calculationTimer.Tick += (_, _) => UpdateCalculationDuration();
        PlanSelector.ItemsSource = planChoices;
        PlanSelector.DisplayMemberPath = nameof(PlanChoice.Title);
        BindOrder();
        BindPlannerOptions();
        ResetCamera();
    }

    private void Import_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog { Filter = "订单文件|*.json;*.xlsx|JSON|*.json|Excel|*.xlsx" };
        if (dialog.ShowDialog() != true) return;
        try
        {
            currentOrder = InputLoader.ReadFile(dialog.FileName);
            currentResult = null;
            BindOrder();
            StatusText.Text = $"已导入订单 {currentOrder.OrderId}";
        }
        catch (Exception ex) { Error(ex.Message); }
    }

    private void SaveExcel_Click(object sender, RoutedEventArgs e)
    {
        if (!CommitEditor()) return;
        var dialog = new SaveFileDialog { Filter = "Excel 工作簿|*.xlsx", FileName = "码垛订单.xlsx" };
        if (dialog.ShowDialog() != true) return;
        try { ExcelOrderAdapter.WriteOrder(dialog.FileName, currentOrder); StatusText.Text = "Excel已保存"; }
        catch (Exception ex) { Error(ex.Message); }
    }

    private void Template_Click(object sender, RoutedEventArgs e)
    {
        var source = FindTemplate();
        if (source == null) { Error("找不到 templates\\码垛订单输入模板.xlsx，请先运行项目打包脚本"); return; }
        var dialog = new SaveFileDialog { Filter = "Excel 工作簿|*.xlsx", FileName = "码垛订单输入模板.xlsx" };
        if (dialog.ShowDialog() != true) return;
        File.Copy(source, dialog.FileName, true);
        StatusText.Text = "空白模板已保存";
    }

    private async void Calculate_Click(object sender, RoutedEventArgs e)
    {
        if (!CommitEditor()) return;
        StatusText.Text = $"正在计算：搜索 {plannerOptions.SearchStrategy} · 完整评分 {plannerOptions.QualityPolicy}" +
            $" · 顶部选位 {plannerOptions.TopPlacementPolicy}（参数以本次计算开始时为准）";
        cancellation = new CancellationTokenSource();
        plannerOptions.CancellationToken = cancellation.Token;
        CalculateButton.IsEnabled = false;
        CalculationProgressBar.Value = 0;
        CalculationProgressBar.IsIndeterminate = true;
        CalculationProgressText.Text = "正在准备…";
        calculationWatch.Restart();
        calculationTimer.Start();
        UpdateCalculationDuration();
        try
        {
            var input = currentOrder;
            var activeCancellation = cancellation;
            long lastProgressTick = 0;
            plannerOptions.PlanningProgress = (stage, done, total) =>
            {
                var now = Environment.TickCount64;
                var previous = Interlocked.Read(ref lastProgressTick);
                if (done != 0 && done != total && now - previous < 100) return;
                Interlocked.Exchange(ref lastProgressTick, now);
                Dispatcher.BeginInvoke(new Action(() =>
                {
                    if (!calculationWatch.IsRunning || !ReferenceEquals(cancellation, activeCancellation)) return;
                    CalculationProgressBar.IsIndeterminate = total <= 0;
                    var percent = total <= 0 ? 0 : Math.Min(100, done * 100d / total);
                    CalculationProgressBar.Value = percent;
                    CalculationProgressText.Text = $"{stage} {done:N0}/{total:N0} · {percent:0}%";
                }));
            };
            currentResult = await Task.Run(() => JsonOrderAdapter.Plan(input, plannerOptions));
            JsonPreview.Text = JsonOrderAdapter.Write(currentResult);
            ShowResult();
            CalculationProgressBar.IsIndeterminate = false;
            if (currentResult.Status == PlanStatus.TimeLimitReached)
                CalculationProgressText.Text = $"达到时限 · 顶部待完成 {currentResult.Search.PendingTopJobs:N0}";
            else if (currentResult.Search.Cancelled)
                CalculationProgressText.Text = "已取消 · 搜索未完成";
            else if (currentResult.Search.Truncated || currentResult.Search.PendingTopJobs > 0)
                CalculationProgressText.Text = $"搜索已截断 · 顶部待完成 {currentResult.Search.PendingTopJobs:N0}";
            else
            {
                CalculationProgressBar.Value = 100;
                CalculationProgressText.Text = currentResult.Success ? "计算完成 · 100%" : "计算结束";
            }
        }
        catch (Exception ex)
        {
            CalculationProgressBar.IsIndeterminate = false;
            CalculationProgressText.Text = "计算失败";
            Error(ex.Message);
        }
        finally
        {
            plannerOptions.PlanningProgress = null;
            calculationWatch.Stop();
            calculationTimer.Stop();
            UpdateCalculationDuration();
            CalculateButton.IsEnabled = true;
            cancellation?.Dispose(); cancellation = null;
        }
    }

    private void Cancel_Click(object sender, RoutedEventArgs e) => cancellation?.Cancel();

    private void UpdateCalculationDuration()
    {
        var elapsed = calculationWatch.Elapsed;
        CalculationDurationText.Text = elapsed.TotalMinutes >= 1
            ? $"耗时 {(int)elapsed.TotalMinutes}:{elapsed.Seconds:00}.{elapsed.Milliseconds / 100}"
            : $"耗时 {elapsed.TotalSeconds:0.0} 秒";
    }

    private void Export_Click(object sender, RoutedEventArgs e)
    {
        if (currentResult == null) { Error("请先计算"); return; }
        var dialog = new SaveFileDialog { Filter = "JSON|*.json", FileName = "码垛结果.json" };
        if (dialog.ShowDialog() != true) return;
        File.WriteAllText(dialog.FileName, JsonOrderAdapter.Write(currentResult));
        StatusText.Text = "结果JSON已导出";
    }

    private void BindOrder()
    {
        OrderIdBox.Text = currentOrder.OrderId;
        OrderGrid.ItemsSource = currentOrder.Lines;
        ShowResult();
    }

    private void BindPlannerOptions()
    {
        var gripper = plannerOptions.Gripper ?? new GripperSpecification();
        PalletLength.Text = plannerOptions.Pallet.Length.ToString(CultureInfo.InvariantCulture);
        PalletWidth.Text = plannerOptions.Pallet.Width.ToString(CultureInfo.InvariantCulture);
        MaxStackHeightBox.Text = plannerOptions.Pallet.MaxStackHeight.ToString(CultureInfo.InvariantCulture);
        PlateHeight.Text = plannerOptions.Pallet.IntermediatePalletHeight.ToString(CultureInfo.InvariantCulture);
        ArhatCartonGapBox.Text = plannerOptions.ArhatCartonGap.ToString(CultureInfo.InvariantCulture);
        MaxSearchStatesBox.Text = plannerOptions.MaxSearchStates.ToString(CultureInfo.InvariantCulture);
        MaxPlanningTimeBox.Text = ((int)plannerOptions.MaxPlanningTime.TotalSeconds).ToString(CultureInfo.InvariantCulture);
        TopMergeMinSupportRatioBox.Text = plannerOptions.TopMergeMinSupportRatio.ToString("0.##", CultureInfo.InvariantCulture);
        GripperLengthBox.Text = gripper.Length.ToString(CultureInfo.InvariantCulture);
        GripperWidthBox.Text = gripper.Width.ToString(CultureInfo.InvariantCulture);
        GripperHeightBox.Text = gripper.Height.ToString(CultureInfo.InvariantCulture);
        ClearanceXYBox.Text = gripper.ClearanceXY.ToString(CultureInfo.InvariantCulture);
        ClearanceZBox.Text = gripper.ClearanceZ.ToString(CultureInfo.InvariantCulture);
        RotateGripperBox.IsChecked = gripper.RotateWithCarton;
        ApproachHorizontalBox.Text = plannerOptions.ApproachHorizontalFactor.ToString(CultureInfo.InvariantCulture);
        ApproachHeightBox.Text = plannerOptions.ApproachHeightFactor.ToString(CultureInfo.InvariantCulture);
        ApproachSqueezeBox.Text = plannerOptions.ApproachSqueezeClearance.ToString(CultureInfo.InvariantCulture);
        ContactHeightBox.Text = gripper.ContactHeight.ToString(CultureInfo.InvariantCulture);
        QualityAllowanceBox.Text = plannerOptions.TopQualityHeightAllowance.ToString(CultureInfo.InvariantCulture);
    }

    private void AddLine_Click(object sender, RoutedEventArgs e)
    {
        currentOrder.Lines.Add(new OrderLine { Sku = "新型号", Quantity = 1, Length = 300, Width = 200, Height = 150, UnitsPerTier = 10, CanSupportIntermediatePallet = true });
        OrderGrid.Items.Refresh();
        OrderGrid.SelectedIndex = currentOrder.Lines.Count - 1;
    }

    private void DeleteLine_Click(object sender, RoutedEventArgs e)
    {
        if (OrderGrid.SelectedItem is not OrderLine line) return;
        currentOrder.Lines.Remove(line);
        OrderGrid.Items.Refresh();
    }

    private void PlanSelector_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (PlanSelector.SelectedItem is not PlanChoice choice) { OccupancyList.ItemsSource = null; return; }
        OccupancyList.ItemsSource = PalletOccupancy.Measure(choice.Layers.SelectMany(l => l.Boxes), choice.Pallet);
        var layerChoices = new List<LayerChoice> { new("全部层", null) };
        var cartonLayer = 0;
        var palletLayer = 1;
        foreach (var planLayer in choice.Layers)
            layerChoices.Add(planLayer.Kind == LayerKind.Cartons
                ? new LayerChoice($"纸箱层 {++cartonLayer}" + (planLayer.IsTopMerged ? " · 顶部合并" : string.Empty), planLayer.LayerIndex)
                : new LayerChoice($"第 {++palletLayer} 层托盘", planLayer.LayerIndex));
        LayerSelector.ItemsSource = layerChoices;
        LayerSelector.DisplayMemberPath = nameof(LayerChoice.Title);
        LayerSelector.SelectedIndex = 0;
        ProgressSlider.Maximum = choice.Steps.Count;
        ProgressSlider.Value = ProgressSlider.Maximum;
        cameraTarget = new Point3D(choice.Pallet.Length / 2.0, Math.Max(300, choice.TotalHeight / 2.0), -choice.Pallet.Width / 2.0);
        distance = Math.Max(choice.Pallet.Length, choice.Pallet.Width) * 2.4;
        ResetCamera();
        Render();
    }

    private void LayerSelector_SelectionChanged(object sender, SelectionChangedEventArgs e) => Render();
    private void ProgressSlider_ValueChanged(object sender, RoutedPropertyChangedEventArgs<double> e) { if (IsLoaded) Render(); }
    private void Previous_Click(object sender, RoutedEventArgs e) => Step(-1);
    private void Next_Click(object sender, RoutedEventArgs e) => Step(1);
    private void First_Click(object sender, RoutedEventArgs e) => ProgressSlider.Value = Math.Min(1, ProgressSlider.Maximum);
    private void Full_Click(object sender, RoutedEventArgs e) => ProgressSlider.Value = ProgressSlider.Maximum;

    private void Jump_Click(object sender, RoutedEventArgs e) => JumpToStep();
    private void StepInput_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter) return;
        JumpToStep();
        e.Handled = true;
    }

    private void Play_Click(object sender, RoutedEventArgs e)
    {
        if (timer.IsEnabled) { timer.Stop(); PlayButton.Content = "播放"; }
        else
        {
            if (ProgressSlider.Value >= ProgressSlider.Maximum) ProgressSlider.Value = 0;
            timer.Start(); PlayButton.Content = "暂停";
        }
    }

    private void ResetView_Click(object sender, RoutedEventArgs e) { ResetCamera(); Render(); }

    private void Step(int delta)
    {
        ProgressSlider.Value = Math.Max(0, Math.Min(ProgressSlider.Maximum, ProgressSlider.Value + delta));
        if (ProgressSlider.Value >= ProgressSlider.Maximum) { timer.Stop(); PlayButton.Content = "播放"; }
    }

    private void Render()
    {
        if (PlanSelector.SelectedItem is not PlanChoice choice || Viewport == null) return;
        var layer = (LayerSelector.SelectedItem as LayerChoice)?.Index;
        var index = Math.Clamp((int)ProgressSlider.Value, 0, choice.Steps.Count);
        var state = index == 0 ? VisualizationStep.Empty : choice.Steps[index - 1];
        var totalBoxes = choice.Steps.LastOrDefault()?.CompletedBoxes ?? 0;
        var group = SceneBuilder.Build(choice.Pallet, choice.Layers, state, layer,
            currentResult?.Approach.Conflicts.Select(c => c.PlacementId).ToHashSet(),
            state.CurrentBox?.Station == StationKind.Arhat ? currentResult?.PlanningContext?.Gripper : null);
        Viewport.Children.Clear();
        Viewport.Children.Add(new ModelVisual3D { Content = group });
        StepInput.Text = state.CompletedBoxes.ToString(CultureInfo.InvariantCulture);
        var cartonOrdinal = state.CurrentBox == null ? 0 :
            choice.Layers.Count(l => l.Kind == LayerKind.Cartons && l.LayerIndex <= state.CurrentBox.LayerIndex);
        ProgressText.Text = state.ProgressLabel(totalBoxes);
        CurrentPlacementText.Text = state.DetailLabel(cartonOrdinal);
    }

    private void JumpToStep()
    {
        if (PlanSelector.SelectedItem is not PlanChoice choice) return;
        var totalBoxes = choice.Steps.LastOrDefault()?.CompletedBoxes ?? 0;
        if (!int.TryParse(StepInput.Text, out var step) || step < 0 || step > totalBoxes)
        {
            Error($"请输入 0 到 {totalBoxes} 之间的整数");
            return;
        }
        if (step == 0) { ProgressSlider.Value = 0; return; }
        for (var i = 0; i < choice.Steps.Count; i++)
            if (choice.Steps[i].CurrentBox != null && choice.Steps[i].CompletedBoxes == step)
            {
                ProgressSlider.Value = i + 1;
                return;
            }
    }

    private bool CommitEditor()
    {
        OrderGrid.CommitEdit(DataGridEditingUnit.Cell, true);
        OrderGrid.CommitEdit(DataGridEditingUnit.Row, true);
        if (!TryInt(PalletLength.Text, out var l) || !TryInt(PalletWidth.Text, out var w) ||
            !TryInt(MaxStackHeightBox.Text, out var h) || !TryInt(PlateHeight.Text, out var p))
        { Error("托盘尺寸必须是大于0的整数"); return false; }
        currentOrder.OrderId = OrderIdBox.Text.Trim();
        if (!TryNonNegative(MaxSearchStatesBox.Text, out var maxSearchStates))
        { Error("最大搜索状态数必须是非负整数，0表示不限制"); return false; }
        if (!TryNonNegative(MaxPlanningTimeBox.Text, out var maxPlanningSeconds))
        { Error("时间上限必须是非负整数秒，0表示不限制"); return false; }
        if (!TryNonNegative(ArhatCartonGapBox.Text, out var arhatCartonGap))
        { Error("叠罗汉纸箱间隙必须是非负整数"); return false; }
        if (!double.TryParse(TopMergeMinSupportRatioBox.Text, NumberStyles.Float, CultureInfo.InvariantCulture,
                out var topMergeMinSupportRatio) || topMergeMinSupportRatio <= 0 || topMergeMinSupportRatio > 1)
        { Error("顶部合并最小支撑比例必须大于0且不超过1"); return false; }
        if (!TryNonNegative(GripperLengthBox.Text, out var gl) || !TryNonNegative(GripperWidthBox.Text, out var gw) ||
            !TryNonNegative(GripperHeightBox.Text, out var gh) || !TryNonNegative(ClearanceXYBox.Text, out var xy) ||
            !TryNonNegative(ClearanceZBox.Text, out var z))
        { Error("夹具尺寸和安全间隙必须是非负整数"); return false; }
        if (gl == 0 || gw == 0 || gh == 0)
        { Error("生产过渡点/避碰模式必须填写实际夹具长、宽、高"); return false; }
        if (!double.TryParse(ApproachHorizontalBox.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out var horizontal) ||
            !double.TryParse(ApproachHeightBox.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out var heightFactor) ||
            !double.TryParse(ApproachSqueezeBox.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out var squeeze) ||
            !double.TryParse(ContactHeightBox.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out var contact) ||
            !TryNonNegative(QualityAllowanceBox.Text, out var allowance))
        { Error("请填写合法的过渡点参数及质量高度额度"); return false; }
        plannerOptions = new PlannerOptions
        {
            Pallet = new PalletSpecification
            {
                Length = l, Width = w, MaxStackHeight = h, IntermediatePalletHeight = p
            },
            ArhatCartonGap = arhatCartonGap,
            ApproachHorizontalFactor = horizontal, ApproachHeightFactor = heightFactor,
            ApproachSqueezeClearance = squeeze,
            TopQualityHeightAllowance = allowance,
            TopMergeMinSupportRatio = topMergeMinSupportRatio,
            MaxSearchStates = maxSearchStates,
            MaxPlanningTime = TimeSpan.FromSeconds(maxPlanningSeconds),
            Gripper = new GripperSpecification
            {
                Length = gl, Width = gw, Height = gh, ClearanceXY = xy, ClearanceZ = z, ContactHeight = contact,
                RotateWithCarton = RotateGripperBox.IsChecked == true
            }
        };
        return true;
    }

    private void ShowResult()
    {
        if (currentResult == null)
        {
            planChoices.Clear(); TimelineList.ItemsSource = null; return;
        }
        InputCount.Text = currentResult.Summary.InputCartons.ToString();
        Conservation.Text = currentResult.Summary.ConservationOk ? "通过" : "失败";
        PalletCounts.Text = $"{currentResult.Summary.HalfPalletCount} / {currentResult.Summary.ArhatStackCount}";
        SearchStates.Text = $"{currentResult.Search.StatesEvaluated:N0} · {currentResult.Search.TotalPlanningMilliseconds / 1000d:0.0}s";
        var proof = currentResult.Search.ArhatStackOptimalityProven ? "垛数已证明最优" : "垛数未证明最优";
        var search = $"叠罗汉垛 {currentResult.Summary.ArhatStackCount}/{currentResult.Search.LowerBoundArhatStackCount}（{proof}），" +
                     $"物理托盘 {currentResult.Summary.PhysicalPalletCount}/{currentResult.Search.LowerBoundPhysicalPalletCount}（Gap {currentResult.Search.PhysicalPalletOptimalityGap}）";
        var issues = currentResult.Errors.Concat(currentResult.Warnings).Select(x => x.Message).ToList();
        StatusText.Text = $"{search}；顶部合并节省 {currentResult.Summary.SavedPalletCount}；呼叫顺序：{string.Join(" → ", currentResult.SkuCallSequence)}" +
                          (issues.Count == 0 ? string.Empty : $"；{string.Join("；", issues)}");
        var q = currentResult.Quality;
        var context = currentResult.PlanningContext;
        if (context != null)
        {
            var measured = QualityComparison.Measure(currentResult, context.Pallet);
            StatusText.Text += $"\n叠罗汉外包络利用率 {measured.EnvelopeUtilization:P1} · 扣除中间托盘空间后 {measured.CartonSpaceUtilization:P1}" +
                $" · 限高下半区占用率 {measured.LowerHalfOccupancy:P1}（几何指标，非机械臂安全证明）";
        }
        StatusText.Text += context == null ? "\n旧结果未记录夹具配置，不绘制推测的工具实体。" :
            $"\n策略 {context.SearchStrategy} · 评分 {context.QualityPolicy} · 顶部选位 {context.TopPlacementPolicy} · 抓取 {context.Gripper?.Anchor}（箱中心点，非TCP）";
        var d = currentResult.Search;
        StatusText.Text += $"\nStructured流程完成：{(context == null ? "旧结果未记录" : context.SearchStrategy != PlannerSearchStrategy.Structured ? "Legacy不适用" : d.StrategyFlowCompleted.ToString())} · 状态保护：{d.StateLimitReached} · 时间保护：{d.TimeLimitReached} · 取消：{d.Cancelled}" +
            $"\n初始顺序 {d.InitialOrdersEvaluated} · 冻结代表 {d.FrozenOrderRepresentatives} · 邻域顺序 {d.NeighborhoodOrdersEvaluated}" +
            $"\n局部目录 {d.TopCatalogParents} · 布局 {d.TopCatalogLayouts} · 组合 {d.TopCombinationsEvaluated} · 认证评分剪枝 {d.TopCombinationScorePrunes}" +
            $"\n无需水平精排的已支配布局 {d.TopCompactionSeedsPruned} · 物料高度支配的组合项 {d.TopCatalogMaterialPrunes}" +
            $"\n顺序生成 {d.OrderGenerationMilliseconds}ms · 局部几何 {d.TopGeometryMilliseconds}ms · 组合 {d.TopCombinationMilliseconds}ms · 最终重放 {d.FinalOutputReplayMilliseconds}ms";
        StatusText.Text += $"\n顶部逐箱坐标扫描 {d.TopScanPositions:N0} · 实体检查 {d.TopScanGeometryChecks:N0}" +
            $" · 空间评分 {d.TopScanSpatialScores:N0} · 空间上界跳过 {d.TopScanSpatialBoundPrunes:N0}";
        StatusText.Text += $"\n路径：{currentResult.Approach.Status} · 可执行：{currentResult.IsExecutable}" +
            $"\n路径增托：{currentResult.Summary.PathAddedPalletCount}（本顺序几何基线）" +
            $"\n空洞 {q.SlabVoidRatio:P1} · 孤立距 {q.MaximumIsolation:0.0}mm · 支撑 {q.MinimumSupportRatio:P1}" +
            $"\n高度 {q.Height} / Hmin {q.MinimumFeasibleHeight}mm · 级别 {q.MaximumStackLevel}" +
            $"\n物料均高 {q.VerticalMaterialCenter:0.00}mm · 高度RMS {(context == null ? "旧结果未记录" : q.MaterialHeightRms.ToString("0.00") + "mm")}" +
            $"\n候选墙钟 {d.CandidateEvaluationMilliseconds}ms · 路径候选累计 {d.ApproachPlanningMilliseconds}ms" +
            $"\n路径分组 {currentResult.Approach.SearchGroups} · 组内状态 {currentResult.Approach.SearchStates:N0} · 方向消除 {currentResult.Approach.DirectionCandidatesEliminated}/{currentResult.Approach.DirectionCandidates}" +
            $"\n整垛模板命中/新建 {d.PathCollisionCacheHits:N0}/{d.PathCollisionCacheMisses:N0} · incumbent剪枝 {d.CandidatesPrunedByIncumbent:N0}" +
            $"\nSKU子集DP {d.SubsetDpOrdersGenerated:N0} · 二维预评分 {d.SurrogateOrdersScored:N0} · 邻域中心 {d.SkuNeighborhoodsExpanded:N0}" +
            $"\n首次可执行 {d.FirstExecutableMilliseconds}ms · 首次节托 {d.FirstTopSavingMilliseconds}ms · 最近改善 {d.LastImprovementMilliseconds}ms" +
            $"\n顶部订阅累计 {d.TopMergeCandidates:N0} · 完整实评 {d.TopMergeCandidatesEvaluated:N0} · 待完成 {d.PendingTopJobs:N0}" +
            $"\n独立顶部几何任务 {d.UniqueTopGeometryJobs:N0} · 几何复用 {d.TopGeometryCacheHits:N0} · 局部路径复用 {d.TopLocalPathCacheHits:N0}" +
            $"\n路径矩阵 {d.PathMatricesBuilt:N0} · 实算箱对 {d.PathActualPairChecks:N0} · 缓存 {d.PathCacheBytes / 1048576d:0.0}MiB · 淘汰 {d.PathCacheEvictions:N0}" +
            $"\n顶部调度墙钟 {d.TopLayerMergeMilliseconds}ms · 选中重放 {d.ExecutionValidationMilliseconds}ms" +
            $"\n分垛边界 {d.StackBoundaryCandidates}候选 / {d.StackBoundaryLayouts}布局 / {d.StackBoundaryExecutable}可执行 · {d.StackBoundaryMilliseconds}ms · 降高后并垛 {d.StackBoundaryConsolidations}" +
            $"\n混SKU四柱层 {d.MixedSkuSupportLayers} · 跨SKU列任务/布局 {d.CrossSkuColumnJobs}/{d.CrossSkuColumnLayouts} · 跨SKU块尝试 {d.CrossSkuBlockAttempts}" +
            $"\n固定层策略 {(string.IsNullOrEmpty(context?.FixedPatternPolicy) ? "旧结果未记录" : context.FixedPatternPolicy)} · 保留 {d.RetainedFixedLayerCount}层/{d.RetainedFixedCartonCount}箱 · 乐观上界 {d.FixedLayerUpperBound}层" +
            $"\n顶部子步骤(ms)：生成 {d.TopGeometryMilliseconds} · 克隆 {d.TopCloneMilliseconds} · 评分 {d.TopScoringMilliseconds} · 路径 {d.TopPathMilliseconds} · 重放 {d.TopReplayMilliseconds}" +
            $"\n父箱复制：延后 {d.TopParentCartonsDeferred:N0} · 实际 {d.TopParentCartonsCopied:N0} · 原顶部免复制 {d.TopDiscardedCartonsNotCopied:N0}" +
            $"\n生成分项(ms)：快排 {d.TopFastGeometryMilliseconds} · 块 {d.TopBlockGeometryMilliseconds} · 回溯 {d.TopDeepGeometryMilliseconds} · 固定下层 {d.TopFixedGeometryMilliseconds} · 平移 {d.TopCompactionGeometryMilliseconds}" +
            $"\n完整评分复用/新算 {d.TopQualityCacheHits:N0}/{d.TopQualityCacheMisses:N0} · 竖列任务复用/新建 {d.TopColumnCacheHits:N0}/{d.TopColumnJobsCreated:N0}" +
            $"\n单垛评分原始项复用/新算 {d.TopStackScoreCacheHits:N0}/{d.TopStackScoreCacheMisses:N0} · 缓存 {d.TopStackScoreCacheBytes / 1048576d:0.0}MiB · 淘汰 {d.TopStackScoreCacheEvictions:N0}" +
            $"\n完整重放复用/新验 {d.TopReplayCacheHits:N0}/{d.TopReplayCacheMisses:N0} · 构键 {d.TopReplayKeyMilliseconds}ms · 缓存 {d.TopReplayCacheBytes / 1048576d:0.0}MiB · 淘汰 {d.TopReplayCacheEvictions:N0}" +
            $"\n活跃上下文 {d.TopActiveContexts:N0} · 部分保留量采样 {d.TopSampledRetainedBytes / 1048576d:0.0}MiB（非进程内存） · 已测标识共享 {d.TopTestedLogicalKeyBytes / 1048576d:0.0}→{d.TopTestedDistinctKeyBytes / 1048576d:0.0}MiB" +
            $"\n注册键逻辑/压缩估算 {d.TopRegisteredLogicalKeyBytes / 1048576d:0.0}/{d.TopRegisteredKeyBytes / 1048576d:0.0}MiB · 父层共享命中 {d.TopSnapshotLayerHits:N0} · 快照缓存 {d.TopSnapshotCacheBytes / 1048576d:0.0}MiB" +
            $"\n同成本高度必要条件排除 {d.TopHeightBoundPrunes:N0} 次（不限制可改善垛数/托盘数的分支）" +
            $"\n部分布局路径必要条件 {d.TopPrefixPathChecks:N0} 次 · 排除 {d.TopPrefixPathPrunes:N0} 个不可执行前缀 · {d.TopPrefixPathMilliseconds:N0}ms" +
            $"\n已提交可执行候选最低高度（非全局下界）：{string.Join("；", d.FeasibleHeightGroups.Select(g => $"{g.ArhatStackCount}垛/{g.ArhatPhysicalPalletCount}叠罗汉托盘 {g.MinimumHeight}mm"))}" +
            $"\n深搜新状态/重复 {d.TopDeepNewStates:N0}/{d.TopDeepDuplicateStates:N0} · 竖列二维新状态/重复 {d.TopColumnNewStates:N0}/{d.TopColumnDuplicateStates:N0} · 状态标识峰值 {(d.TopDeepPeakKeyBytes + d.TopColumnPeakKeyBytes) / 1048576d:0.0}MiB（分项峰值和）" +
            $"\n续算档案检查 {d.TopContinuationMilliseconds}ms · 累计保留/安全支配 {d.TopContinuationProfilesKept:N0}/{d.TopContinuationProfilesPruned:N0} · 统计复用 {d.TopContinuationCacheHits:N0}" +
            $"\n局部路径缓存 {d.TopLocalPathCacheBytes / 1048576d:0.0}MiB · 闲置几何缓存 {d.TopIdleGeometryCacheBytes / 1048576d:0.0}MiB · 留存几何任务 {d.TopRetainedGeometryJobs:N0}（非内存总量）" +
            string.Concat(currentResult.Approach.PalletChanges.Select(p => "\n" + p.Message)) +
            string.Concat(currentResult.Approach.Conflicts.Select(c => $"\n[{c.Reason}] {c.PlacementId} ↔ {c.ObstaclePlacementId}: {c.Message}"));
        TimelineList.ItemsSource = currentResult.TaskSteps.Select(s => new TimelineItem(
            $"{s.Sequence:000}  {s.Type}", $"{s.Station} · {s.Sku ?? "-"} · 数量{s.Quantity} · {s.PalletId ?? "-"}")).ToList();
        planChoices.Clear();
        var resultPallet = currentResult.PlanningContext?.Pallet ?? plannerOptions.Pallet;
        foreach (var half in currentResult.HalfPallets)
            planChoices.Add(new PlanChoice($"半托 {half.PalletId} · {half.Sku}", resultPallet, half.Layers, half.TotalHeight, SceneBuilder.CreateSteps(half.Layers)));
        foreach (var stack in currentResult.ArhatStacks)
            planChoices.Add(new PlanChoice($"叠罗汉 {stack.StackId}", resultPallet, stack.Layers, stack.TotalHeight, SceneBuilder.CreateSteps(stack.Layers)));
        PlanSelector.SelectedIndex = planChoices.Count > 0 ? 0 : -1;
    }

    private void Viewport_MouseDown(object sender, MouseButtonEventArgs e)
    {
        lastMouse = e.GetPosition(Viewport);
        dragButton = e.ChangedButton;
        Viewport.CaptureMouse();
    }

    private void Viewport_MouseUp(object sender, MouseButtonEventArgs e) { dragButton = null; Viewport.ReleaseMouseCapture(); }

    private void Viewport_MouseMove(object sender, MouseEventArgs e)
    {
        if (dragButton == null) return;
        var p = e.GetPosition(Viewport); var dx = p.X - lastMouse.X; var dy = p.Y - lastMouse.Y; lastMouse = p;
        if (dragButton == MouseButton.Left) { yaw += dx * 0.35; pitch = Math.Max(-5, Math.Min(82, pitch - dy * 0.3)); }
        else if (dragButton == MouseButton.Right)
        {
            cameraTarget.Offset(-dx * distance / 900, dy * distance / 900, 0);
        }
        UpdateCamera();
    }

    private void Viewport_MouseWheel(object sender, MouseWheelEventArgs e)
    {
        distance *= e.Delta > 0 ? 0.88 : 1.14;
        distance = Math.Max(450, Math.Min(12000, distance));
        UpdateCamera();
    }

    private void ResetCamera() { yaw = 45; pitch = 28; UpdateCamera(); }

    private void UpdateCamera()
    {
        var yawRad = yaw * Math.PI / 180; var pitchRad = pitch * Math.PI / 180;
        var horizontal = distance * Math.Cos(pitchRad);
        var position = new Point3D(cameraTarget.X + horizontal * Math.Cos(yawRad),
            cameraTarget.Y + distance * Math.Sin(pitchRad), cameraTarget.Z + horizontal * Math.Sin(yawRad));
        camera.Position = position;
        camera.LookDirection = cameraTarget - position;
        camera.UpDirection = new Vector3D(0, 1, 0);
        camera.NearPlaneDistance = 1;
        camera.FarPlaneDistance = 30000;
    }

    private static bool TryInt(string text, out int value) => int.TryParse(text, out value) && value > 0;
    private static bool TryNonNegative(string text, out int value) => int.TryParse(text, out value) && value >= 0;
    private static void Error(string message) => MessageBox.Show(message, "码垛算法实验台", MessageBoxButton.OK, MessageBoxImage.Warning);

    private static string? FindTemplate()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        for (var i = 0; i < 8 && dir != null; i++, dir = dir.Parent)
        {
            var path = Path.Combine(dir.FullName, "templates", "码垛订单输入模板.xlsx");
            if (File.Exists(path)) return path;
        }
        return null;
    }

    private static OrderPlanRequest NewOrder() => new()
    {
        OrderId = "ARHAT-DEMO",
        Lines = new List<OrderLine>
        {
            new() { Sku = "00101", Quantity = 14, Length = 510, Width = 340, Height = 120, Weight = 2400, UnitsPerTier = 6 },
            new() { Sku = "00102", Quantity = 4, Length = 250, Width = 200, Height = 140, Weight = 1800, UnitsPerTier = 8 }
        }
    };

    private sealed record PlanChoice(string Title, PalletSpecification Pallet, List<LayerPlan> Layers, int TotalHeight, IReadOnlyList<VisualizationStep> Steps);
    private sealed record LayerChoice(string Title, int? Index);
    private sealed record TimelineItem(string Title, string Detail);
}
