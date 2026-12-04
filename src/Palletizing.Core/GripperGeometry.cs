using System;

namespace Palletizing.Core;

public enum GripperAnchor { Center }
public enum QualityPolicy { Legacy, LowFirst }
public enum PlannerSearchStrategy { LegacyExplore, Structured }
public enum TopPlacementPolicy { OriginFirst, SpaceCompact }
public enum PathConflictReason { None, InvalidGeometry, SqueezeDirection, CartonSweep, GripperSweep, IntermediatePallet, DependencyBlocked }

/// <summary>夹具实体安全包围盒，世界坐标mm。不是机器人TCP。</summary>
public struct GripperEnvelope
{
    public double X { get; set; }
    public double Y { get; set; }
    public double Z { get; set; }
    public double Length { get; set; }
    public double Width { get; set; }
    public double Height { get; set; }
}

/// <summary>规划、原点位重放及显示共用；只支持已实现的中心吸取。</summary>
public static class GripperGeometry
{
    public static GripperEnvelope At(BoxPlacement carton, GripperSpecification gripper, ApproachPoint? point = null)
    {
        if (carton == null) throw new ArgumentNullException(nameof(carton));
        if (gripper == null) throw new ArgumentNullException(nameof(gripper));
        if (gripper.Anchor != GripperAnchor.Center) throw new ArgumentOutOfRangeException(nameof(gripper.Anchor));
        var rotated = gripper.RotateWithCarton && carton.Orientation == 2;
        var l = (rotated ? gripper.Width : gripper.Length) + 2.0 * gripper.ClearanceXY;
        var w = (rotated ? gripper.Length : gripper.Width) + 2.0 * gripper.ClearanceXY;
        return new GripperEnvelope { X = (point?.X ?? carton.X) - l / 2,
            Y = (point?.Y ?? carton.Y) - w / 2,
            Z = (point?.Z ?? carton.Z) + gripper.ContactHeight - gripper.ClearanceZ,
            Length = l, Width = w, Height = gripper.Height + 2.0 * gripper.ClearanceZ };
    }
    internal static GripperSpecification Copy(GripperSpecification g) => new GripperSpecification {
        Anchor = g.Anchor, Length = g.Length, Width = g.Width, Height = g.Height,
        ContactHeight = g.ContactHeight, ClearanceXY = g.ClearanceXY, ClearanceZ = g.ClearanceZ,
        RotateWithCarton = g.RotateWithCarton };
}

/// <summary>本次实际规划配置摘要。缺失表示旧结果未记录，不可由当前界面设置补认证。</summary>
public sealed class PlanningContext
{
    internal static PlanningContext Capture(PlannerOptions o) => new PlanningContext {
        FixedPatternPolicy = "StacksThenFixedLayersThenPallets",
        SearchStrategy=o.SearchStrategy,QualityPolicy=o.QualityPolicy,TopPlacementPolicy=o.TopPlacementPolicy,
        Gripper=o.Gripper==null?null:GripperGeometry.Copy(o.Gripper),
        Pallet=o.Pallet==null?null!:new PalletSpecification { Length=o.Pallet.Length,Width=o.Pallet.Width,
            MaxStackHeight=o.Pallet.MaxStackHeight,IntermediatePalletHeight=o.Pallet.IntermediatePalletHeight },
        ApproachEnabled=o.ApproachEnabled,ApproachHorizontalFactor=o.ApproachHorizontalFactor,
        ApproachHeightFactor=o.ApproachHeightFactor,ApproachSqueezeClearance=o.ApproachSqueezeClearance,
        CollisionEnabled=o.CollisionEnabled,ArhatCartonGap=o.ArhatCartonGap,
        TopLayerMergeEnabled=o.TopLayerMergeEnabled,TopMergeMinSupportRatio=o.TopMergeMinSupportRatio,
        TopQualityEnabled=o.TopQualityEnabled,TopQualityHeightAllowance=o.TopQualityHeightAllowance,
        MaxSearchStates=o.MaxSearchStates,MaxPlanningTime=o.MaxPlanningTime };
    public PlannerSearchStrategy SearchStrategy { get; set; }
    /// <summary>空值表示历史结果未记录此策略，不能用当前策略替其认证。</summary>
    public string FixedPatternPolicy { get; set; } = "";
    public QualityPolicy QualityPolicy { get; set; }
    public TopPlacementPolicy TopPlacementPolicy { get; set; }
    public GripperSpecification? Gripper { get; set; }
    public PalletSpecification Pallet { get; set; } = new PalletSpecification();
    public bool ApproachEnabled { get; set; }
    public double ApproachHorizontalFactor { get; set; }
    public double ApproachHeightFactor { get; set; }
    public double ApproachSqueezeClearance { get; set; }
    public bool CollisionEnabled { get; set; }
    public int ArhatCartonGap { get; set; }
    public bool TopLayerMergeEnabled { get; set; }
    public double TopMergeMinSupportRatio { get; set; }
    public bool TopQualityEnabled { get; set; }
    public int TopQualityHeightAllowance { get; set; }
    public int MaxSearchStates { get; set; }
    public TimeSpan MaxPlanningTime { get; set; }
    public string CoordinateReference { get; set; } = "CartonTopCenter";
}
