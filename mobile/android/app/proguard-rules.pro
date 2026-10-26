# Flutter and Chaquopy inject their own JNI/reflection keep rules. Do not
# preserve every application class: R8 must be able to rename our Kotlin code.
-keepattributes SourceFile,LineNumberTable
-renamesourcefileattribute SourceFile
