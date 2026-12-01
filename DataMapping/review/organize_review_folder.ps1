# Run from DataMapping\review in Windows PowerShell.
$ErrorActionPreference = "Stop"
$root = (Get-Location).Path
if (!(Test-Path (Join-Path $root "01_Scripts")) -or !(Test-Path (Join-Path $root "04_Label_Review"))) {
    throw "Run this script from DataMapping\review. Required task folders were not found."
}

$archive = Join-Path $root ("07_Archive\cleanup_" + (Get-Date -Format "yyyyMMdd_HHmmss"))
New-Item -ItemType Directory -Force -Path $archive | Out-Null
$scriptArchive = Join-Path $archive "superseded_scripts"
$draftArchive = Join-Path $archive "superseded_task_files"
New-Item -ItemType Directory -Force -Path $scriptArchive,$draftArchive | Out-Null

function Move-ToArchive($relativePath, $destinationFolder) {
    $source = Join-Path $root $relativePath
    if (Test-Path -LiteralPath $source) {
        $dest = Join-Path $destinationFolder ([IO.Path]::GetFileName($source))
        if (Test-Path -LiteralPath $dest) { throw "Archive name collision: $dest" }
        Move-Item -LiteralPath $source -Destination $dest
        Write-Host "ARCHIVED: $relativePath"
    }
}
function Copy-Canonical($sourceRelative, $targetRelative) {
    $source = Join-Path $root $sourceRelative
    $target = Join-Path $root $targetRelative
    if (!(Test-Path -LiteralPath $source)) { throw "Required source missing: $sourceRelative" }
    if (Test-Path -LiteralPath $target) {
        Move-ToArchive $targetRelative $draftArchive
    }
    Copy-Item -LiteralPath $source -Destination $target
    Write-Host "CREATED canonical file: $targetRelative"
}

# 1) Put unique root-level Python scripts into 01_Scripts.
#    Delete a root script only when its SHA256 exactly matches the copy already in 01_Scripts.
Get-ChildItem -LiteralPath $root -File -Filter "*.py" | ForEach-Object {
    $src = $_.FullName
    $nested = Join-Path (Join-Path $root "01_Scripts") $_.Name
    if (Test-Path -LiteralPath $nested) {
        $h1 = (Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash
        $h2 = (Get-FileHash -LiteralPath $nested -Algorithm SHA256).Hash
        if ($h1 -eq $h2) {
            Remove-Item -LiteralPath $src
            Write-Host "DELETED exact duplicate script: $($_.Name)"
        } else {
            Move-ToArchive ($_.Name) $scriptArchive
            Write-Host "ARCHIVED differing script version: $($_.Name)"
        }
    } else {
        Move-Item -LiteralPath $src -Destination $nested
        Write-Host "MOVED script to 01_Scripts: $($_.Name)"
    }
}

# 2) Keep one canonical label-review file pair. Preserve older versions in Archive.
Copy-Canonical "04_Label_Review\label_review_final.csv" "04_Label_Review\label_review.csv"
Copy-Canonical "04_Label_Review\label_review_final.xlsx" "04_Label_Review\label_review.xlsx"
Move-ToArchive "04_Label_Review\label_review_consolidated_v2.csv" $draftArchive
Move-ToArchive "04_Label_Review\Polypharmacy_Product_Level_Review_v1.xlsx" $draftArchive
Move-ToArchive "04_Label_Review\Polypharmacy_Product_Level_Review_v2_Proposed.xlsx" $draftArchive
Move-ToArchive "04_Label_Review\label_review_final.csv" $draftArchive
Move-ToArchive "04_Label_Review\label_review_final.xlsx" $draftArchive

# 3) Keep the most complete prepared missing-label register as the working file.
Copy-Canonical "05_Missing_Labels\missing_labels_prepared.csv" "05_Missing_Labels\missing_labels.csv"
Move-ToArchive "05_Missing_Labels\missing_labels_prepared.csv" $draftArchive
Move-ToArchive "05_Missing_Labels\missing_labels_updated_v2.csv" $draftArchive

# 4) Keep the team-review version of the 20-drug shortlist.
Move-ToArchive "06_Drug_Selection\Task3_Selected_Drugs_Proposal.csv" $draftArchive

# 5) Move root-level draft workbook and old organization manifest to Archive.
Move-ToArchive "Polypharmacy_Label_Review_Workbook_Draft.xlsx" $draftArchive
Move-ToArchive "organization_manifest.csv" $draftArchive

# 6) Remove only byte-identical duplicate evidence files in the archive.
$e1 = Join-Path $root "03_Extracted_Evidence\spl_product_level_errors_v1.csv"
$e2 = Join-Path $root "07_Archive\spl_fetch_errors_v2.csv"
if ((Test-Path $e1) -and (Test-Path $e2)) {
    $h1 = (Get-FileHash -LiteralPath $e1 -Algorithm SHA256).Hash
    $h2 = (Get-FileHash -LiteralPath $e2 -Algorithm SHA256).Hash
    if ($h1 -eq $h2) {
        Remove-Item -LiteralPath $e2
        Write-Host "DELETED exact duplicate archived error file: spl_fetch_errors_v2.csv"
    }
}

Write-Host ""
Write-Host "CLEANUP COMPLETE."
Write-Host "Canonical task files:"
Write-Host "  04_Label_Review\label_review.csv"
Write-Host "  04_Label_Review\label_review.xlsx"
Write-Host "  05_Missing_Labels\missing_labels.csv"
Write-Host "  06_Drug_Selection\selected_drugs_team_review_draft.csv"
Write-Host "Older drafts were preserved under: $archive"
Write-Host "No PrimeKG graph data or mapping outputs were fabricated or changed."
