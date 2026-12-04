using Palletizing.Core;

namespace Palletizing.Testing;

public static class InputLoader
{
    public static OrderPlanRequest ReadFile(string path)
    {
        var extension = Path.GetExtension(path).ToLowerInvariant();
        return extension switch
        {
            ".json" => JsonOrderAdapter.Read(File.ReadAllText(path)),
            ".xlsx" => ExcelOrderAdapter.Read(path),
            _ => throw new InputFormatException("仅支持 .json 或 .xlsx 输入文件")
        };
    }
}
